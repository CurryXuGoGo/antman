"""6.3b 附注明细表重建：在「合并财务报表项目注释」中按标题定位明细表（如 存货分类），
按坐标重建为 {header, rows}，rows=[label, [期末, 期初]]——与主报表结构一致，
取值列（如 账面价值）由配置 notes_tables 指定：表头中该列名出现两次，左=期末、右=期初。

与主报表相比需多处理几种版式（均为实测）：
- 同名段落：会计政策正文里也有「（1）存货分类」，以标题后是否出现表头关键词区分；
- 表头跨页：标题页只有「项目 期末余额 期初余额」，列名在下一页；
- 单元格内数字折行：整数部分与小数部分分两行、右边缘对齐（泸州老窖 2024）；
- 相邻单元格粘连成一个词（山西汾酒 2020「406,912,137.711,544,934.12」）；
- 标签折行 / 逐字竖排（贵州茅台 2009「原/材/料」、山西汾酒 2020「库存商」+「品」）。
结果缓存到 {公司}/JSON/{原名}_{表名}.json。
"""
import json
import os
import re

import pdfplumber

from . import reconstruct
from .log import get_logger
from .match import match_key

log = get_logger("extractor.notes_table")

NUM = reconstruct.NUMBER_RE
# 金额（兼容年报原文偶见的 1~3 位小数，如泸州老窖 2024「10,739,545,764.821」）
NUM_LENIENT = re.compile(r"-?\d{1,3}(?:,\d{3})*\.\d{1,3}")
# 粘连词中的数字子串
NUM_SUB = re.compile(r"-?\d{1,3}(?:,\d{3})*\.\d{2}")
# 折行数字的整数部分：非完整金额，形如「10,739,545,7」「114,546,157.」「33,483,975.0」
WRAP_HEAD = re.compile(r"-?[\d,]*\d(?:\.\d{0,2})?")
# 折行数字的小数部分：形如「64.82」「41」「0」「.35」
WRAP_TAIL = re.compile(r"^\d{0,3}(?:\.\d{1,2})?")
# 数字片段（含千分位或小数点；折行未拼接成功时也按数字处理，不混入标签）
NUM_FRAGMENT = re.compile(r"-?[\d,]*\d(?:\.\d{1,3})?")
# 金额末尾的脚注引用数字（文本层把右上角的脚注号粘成第三位小数）
FOOTNOTE_DIGIT = re.compile(r"\.\d{3}$")
# 下一个编号标题（如「(2) 存货跌价准备…」「7、其他流动资产」），数字本身（如 1.25）不匹配
NEXT_ITEM_RE = re.compile(r"^\s*(?:[（(]\d+[)）]|\d+[、.]\s*[^\d\s])")
# 表头词/碎片：标签向前拼接时遇到即停
HEADER_STOP_RE = re.compile(r"账面余额|跌价准备|账面价值|项目|期末余额|期初余额|期末数|期初数")
PUNCT_RE = re.compile(r"[：:，,。；;（）()、.《]")

_EXTRA_NOISE = [re.compile(r"^[√□]\s*(适用|不适用)$"), re.compile(r"^币种[:：]"), re.compile(r"^单位[:：]")]


def _is_noise(text):
    return reconstruct._is_noise(text) or any(r.search(text) for r in _EXTRA_NOISE)


def find_table_start(pages, table_cfg):
    """按标题定位附注明细表所在页（0-based 索引）；标题后 40 行内（可跨到下一页）须出现全部表头关键词。

    会计政策正文中的同名段落（如「存货分类为：原材料、在产品…」）因无表头关键词而被跳过。
    未找到返回 None。
    """
    title_re = re.compile(table_cfg["title_pattern"])
    keywords = table_cfg["header_keywords"]
    for i, text in enumerate(pages):
        lines = (text or "").split("\n")
        for k, ln in enumerate(lines):
            if not title_re.match(ln.strip()):
                continue
            following = lines[k + 1:k + 41]
            if i + 1 < len(pages):
                following += (pages[i + 1] or "").split("\n")[:40]
            if all(kw in "\n".join(following) for kw in keywords):
                log.info("附注表 %s：定位到第 %d 页", table_cfg["name"], i + 1)
                return i
            log.info("附注表 %s：第 %d 页的 %r 后无表头关键词（疑为会计政策正文），跳过",
                     table_cfg["name"], i + 1, ln.strip())
    log.warning("附注表 %s：未在年报中定位到表格", table_cfg["name"])
    return None


def parse_notes_table(pdf_path, json_path, pages, start, table_cfg, known_labels, force=False):
    """解析附注明细表为 {header, rows}，rows=[label, [期末, 期初]]；命中 JSON 缓存直接读回。

    known_labels：已知行名（归一化），用于折行/竖排标签的归属。
    表头定位失败时不写缓存（下次运行可重试），返回空 rows。
    """
    if not force and os.path.exists(json_path) and os.path.getsize(json_path) > 0:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        log.info("复用表格缓存 %s", json_path)
        return data

    data = _parse(pdf_path, start, table_cfg, known_labels)
    if data is None:
        return {"header": None, "rows": []}
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    log.info("已缓存表格 %s（%d 行）", json_path, len(data["rows"]))
    return data


def _parse(pdf_path, start, table_cfg, known_labels):
    """重建表格；表头中取值列不是恰好两列时记 warning 并返回 None。"""
    with pdfplumber.open(pdf_path) as pdf:
        segments = _collect_segments(pdf, start, re.compile(table_cfg["title_pattern"]))

    value_column = table_cfg["value_column"]
    name = table_cfg["name"]
    rows = []
    header_words = []       # 首个数字行之前出现的取值列表头词 (x0, x1)
    anchors = None          # (左列范围, 右列范围)
    for lines in segments:
        entries = [_to_entry(ln, value_column) for ln in _merge_wrapped_numbers(lines)]
        entries = [e for e in entries if e["label"] or e["nums"]]
        if anchors is None:
            for e in entries:
                if e["nums"]:
                    break
                header_words.extend(e["header_words"])
            if any(e["nums"] for e in entries):
                if len(header_words) != 2:
                    log.warning("附注表 %s：表头中「%s」应出现 2 次（期末/期初），实际 %d 次，无法取数",
                                name, value_column, len(header_words))
                    return None
                anchors = tuple(sorted(header_words))
                log.info("附注表 %s：取值列「%s」表头范围 %s", name, value_column, anchors)
        if anchors is None:
            continue
        left, right = anchors
        entries = _merge_orphan_numbers(entries, left, right, name)

        stop = False
        consumed = set()
        for i, e in enumerate(entries):
            if NEXT_ITEM_RE.match(e["label"]) and rows:
                stop = True       # 下一个编号标题：本表结束
                break
            if not e["nums"]:
                continue
            label, consumed = _resolve_label(entries, i, consumed, known_labels)
            values = [None, None]
            for num in e["nums"]:
                col = _pick_column(num, left, right)
                if col is None:
                    continue      # 账面余额 / 跌价准备等其它列
                if values[col] is not None:
                    log.warning("附注表 %s：行 %r 的「%s」第 %d 列出现 2 个数，取前者 %s",
                                name, label, value_column, col + 1, values[col])
                    continue
                values[col] = num["value"]
            if values == [None, None]:
                log.warning("附注表 %s：行 %r 有数字但均不在「%s」列（疑为原文列错位），已跳过",
                            name, label, value_column)
                continue
            if None in values and match_key(label) != "合计":
                log.warning("附注表 %s：行 %r 的「%s」%s列为空（另一期有值），请核对原文：可能为原文列错位，或该期确实无值",
                            name, label, value_column, "期末" if values[0] is None else "期初")
            rows.append([label, values])
            if match_key(label) == "合计":
                stop = True       # 合计为本表最后一行
                break
        if stop:
            break

    log.info("附注表 %s：重建 %d 行", name, len(rows))
    return {"header": None, "rows": rows}


def _line_text(line):
    """行内词按 x 排序后拼接（聚行时同 top 容差内的词顺序不保证，如「(1) 存货分类」）。"""
    return "".join(w["text"] for w in sorted(line, key=lambda w: w["x0"])).strip()


def _is_wrap_tail_line(line, seg):
    """纯数字短行紧贴在上一行下方（<14pt）时，视为单元格内折行数字的小数部分（山西汾酒 2025「5」「.35」），
    而非页码噪声。"""
    if not seg or not all(WRAP_TAIL.fullmatch(w["text"]) for w in line):
        return False
    top = min(w["top"] for w in line)
    prev = max(w["top"] for w in seg[-1])
    return 0 < top - prev < 14


def _collect_segments(pdf, start, title_re, max_pages=3):
    """从标题行起收集词行，按页分段（页间不拼接）；遇到「注：」或含「合计」行的页之后不再续页。"""
    segments = []
    active = False
    for pi in range(start, min(start + max_pages, len(pdf.pages))):
        seg, stopped = [], False
        for line in reconstruct._group_by_line(pdf.pages[pi].extract_words()):
            text = _line_text(line)
            if not active:
                if title_re.match(text):
                    active = True
                continue
            if _is_noise(text) and not _is_wrap_tail_line(line, seg):
                continue
            if text.startswith("注：") or text.startswith("注:"):
                stopped = True
                break
            seg.append(line)
        if not active:
            break
        segments.append(seg)
        if stopped or any(match_key(_line_text(ln)) == "合计" for ln in seg):
            break
    return segments


def _merge_wrapped_numbers(lines):
    """合并单元格内折行的数字：非完整金额的整数片段，与其后 1~2 行内右边缘对齐的小数片段拼接
    （泸州老窖 2024：整数行与标签行、小数行交错，如「10,739,545,7」+「64.82」）。返回新的行列表。"""
    lines = [list(ln) for ln in lines]
    merged = 0
    for i, line in enumerate(lines):
        for w in line:
            t = w["text"]
            if NUM.match(t) or not WRAP_HEAD.fullmatch(t):
                continue   # 完整金额，或不是折行的整数部分
            for nxt in lines[i + 1:i + 3]:
                for u in nxt:
                    if (u["text"] and WRAP_TAIL.match(u["text"]) and abs(u["x1"] - w["x1"]) <= 1.5
                            and 0 < u["top"] - w["top"] < 14):
                        w["text"] += u["text"]
                        u["text"] = ""
                        merged += 1
                        break
                else:
                    continue
                break
    if merged:
        log.info("附注表：合并 %d 个单元格内折行的数字", merged)
    return [[w for w in ln if w["text"]] for ln in lines]


def _split_glued(text):
    """相邻单元格粘连成一个词时拆出各数字子串；正常词返回 None。"""
    if NUM_LENIENT.fullmatch(text):
        return None
    parts = NUM_SUB.findall(text)
    return parts if len(parts) >= 2 else None


def _join_split_numbers(line):
    """合并同一行内被拆成两个词的数字（山西汾酒 2023：「4」+「,112,369,836.49」，间距仅数 pt）。"""
    words = sorted(line, key=lambda w: w["x0"])
    joined = []
    for w in words:
        if (joined and re.fullmatch(r"-?\d{1,3}", joined[-1]["text"]) and w["text"][:1] in ",."
                and w["x0"] - joined[-1]["x1"] < 3):
            joined[-1]["text"] += w["text"]
            joined[-1]["x1"] = w["x1"]
            continue
        joined.append(dict(w))
    return joined


def _to_entry(line, value_column):
    """把一行词拆成 {label, nums, header_words}：
    nums=[{value, x0, x1}]（含粘连词拆分后的各段）；header_words 为取值列表头词的 (x0, x1)。"""
    label_parts, nums, header_words = [], [], []
    for w in _join_split_numbers(line):
        t = w["text"]
        if t == value_column:
            header_words.append((w["x0"], w["x1"]))
            label_parts.append(t)
            continue
        if NUM_LENIENT.fullmatch(t) or (("," in t or "." in t) and NUM_FRAGMENT.fullmatch(t)):
            if FOOTNOTE_DIGIT.search(t):
                # 年报在金额右上角标注脚注号（红色小字），文本层将其粘为第三位小数，如「4.85」+「1」→「4.851」
                log.info("附注表：剔除金额 %r 末尾的脚注引用数字", t)
                t = t[:-1]
            nums.append({"value": float(t.replace(",", "")), "x0": w["x0"], "x1": w["x1"]})
            continue
        parts = _split_glued(t)
        if parts:
            # 按字符占比估算各段 x 范围（数字为等宽字体，误差不影响归列）
            width = (w["x1"] - w["x0"]) / len(t)
            x = w["x0"]
            for p in parts:
                px1 = x + width * len(p)
                nums.append({"value": float(p.replace(",", "")), "x0": x, "x1": px1})
                x = px1
            continue
        label_parts.append(t)
    return {"label": "".join(label_parts), "nums": nums, "header_words": header_words,
            "top": min((w["top"] for w in line), default=0.0)}


def _merge_orphan_numbers(entries, left, right, name):
    """无标签的孤立数字行（原文排版错位，如泸州老窖 2020 合计行的期末数单独偏上 7pt）
    并入 10pt 内相邻的有标签行，前提是两者落在不同的取值列（不冲突）。"""
    def cols(e):
        return {c for n in e["nums"] if (c := _pick_column(n, left, right)) is not None}

    out = []
    pending = None
    for e in entries:
        if e["nums"] and not e["label"] and not e["header_words"]:
            pending = e
            continue
        if pending is not None:
            target = None
            if e["label"] and abs(e["top"] - pending["top"]) <= 10:
                target = e
            elif out and out[-1]["label"] and abs(pending["top"] - out[-1]["top"]) <= 10:
                target = out[-1]
            if target is not None and not (cols(target) & cols(pending)):
                target["nums"] = target["nums"] + pending["nums"]
                log.info("附注表 %s：孤立数字行并入行 %r", name, target["label"])
            else:
                out.append(pending)
            pending = None
        out.append(e)
    if pending is not None:
        out.append(pending)
    return out


def _pick_column(num, left, right):
    """数字的 x 范围与哪列表头范围重叠更多（需 ≥ 数字宽度 40%）即归该列：0=期末(左)，1=期初(右)。

    与两列都不重叠（账面余额、跌价准备等其它列）返回 None。
    """
    def overlap(rng):
        return max(0.0, min(num["x1"], rng[1]) - max(num["x0"], rng[0]))

    need = 0.4 * (num["x1"] - num["x0"])
    ol, orr = overlap(left), overlap(right)
    if ol < need and orr < need:
        return None
    return 0 if ol >= orr else 1


def _resolve_label(entries, i, consumed, known_labels):
    """行标签 = 本行标签 + 紧邻的前/后纯标签行（处理标签折行、逐字竖排）。

    前向：最多 3 行、未被占用、非表头词；后向：最多 3 行、每行 ≤4 字且无标点。
    拼接方案优先取能匹配已知行名者（最长者优先）；否则取全部前向 + 本行（+ 短后向首行）。
    返回 (标签, 新的已占用行集合)。
    """
    own = entries[i]["label"]
    before = []
    j = i - 1
    while j >= 0 and i - j <= 3 and j not in consumed:
        e = entries[j]
        if e["nums"] or e["header_words"] or HEADER_STOP_RE.search(e["label"]):
            break
        before.insert(0, e["label"])
        j -= 1
    after = []
    j = i + 1
    while j < len(entries) and j - i <= 3 and j not in consumed:
        e = entries[j]
        if (e["nums"] or e["header_words"] or not e["label"] or len(e["label"]) > 4
                or PUNCT_RE.search(e["label"])):
            break
        after.append(e["label"])
        j += 1

    best = None
    for b in range(len(before) + 1):          # 取 before[b:]
        for a in range(len(after) + 1):       # 取 after[:a]
            cand = "".join(before[b:]) + own + "".join(after[:a])
            if cand and match_key(cand) in known_labels:
                if best is None or len(cand) > len(best[0]):
                    used = set(range(i - len(before) + b, i)) | set(range(i + 1, i + 1 + a))
                    best = (cand, used)
    if best:
        return best[0], consumed | best[1]

    # 兜底：全部前向 + 本行；本行与后向首行都很短（竖排标签）时带上后向首行
    label = "".join(before) + own
    used = set(range(i - len(before), i))
    if after and len(after[0]) <= 2 and len(own) <= 2:
        label += after[0]
        used.add(i + 1)
    log.info("附注表：行标签 %r 未匹配已知行名，按相邻标签行拼接", label)
    return label, consumed | used
