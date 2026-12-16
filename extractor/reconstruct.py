"""6.3 表格重建：按坐标把报表词聚类成行，并把数字归到正确列（左=期末/本年、右=期初/上年）。

结果缓存到 {公司}/JSON/{原名}_{报表名}.json，供复跑复用。
单数字行（如“应付票据”某期为空）也能靠 x 坐标正确归属到列。
"""
import json
import os
import re

import pdfplumber

from . import segment
from .log import get_logger

log = get_logger("extractor.reconstruct")

NUMBER_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})*\.\d{2}$")

_NOISE_RES = [
    re.compile(r"^\d{1,3}$"),                 # 页脚页码
    re.compile(r"年度报告全文$"),
    re.compile(r"^(二、财务报表|编制单位|单位：元|财务附注中报表的单位为：元)"),
]


def _is_noise(s):
    return any(r.search(s) for r in _NOISE_RES)


def _group_by_line(words):
    """按 top（垂直坐标）把词聚合成一行（容差 3pt）。"""
    lines = []
    for w in sorted(words, key=lambda w: (round(w["top"], 1), w["x0"])):
        if lines and abs(w["top"] - lines[-1][-1]["top"]) <= 3:
            lines[-1].append(w)
        else:
            lines.append([w])
    return lines


def _column_centers(words):
    """定位数值列中心：对数字词 x0 做单链聚类（间距≤25pt 同列），取成员最多的两簇。

    右对齐导致同列 x0 有数十 pt 跨度；用「成员数主导」可排除注释文字、每股收益等
    少量游离数字，避免被孤立点击穿列检测。
    """
    from collections import Counter

    cnt = Counter(round(w["x0"]) for w in words if NUMBER_RE.match(w["text"]))
    if not cnt:
        return []
    uniq = sorted(cnt)
    groups = [[uniq[0]]]
    for x in uniq[1:]:
        if x - groups[-1][-1] <= 25:
            groups[-1].append(x)
        else:
            groups.append([x])

    clusters = []
    for g in groups:
        n = sum(cnt[x] for x in g)
        center = sum(x * cnt[x] for x in g) / n
        clusters.append((n, center))
    clusters.sort(reverse=True)                 # 按成员数降序
    return sorted(center for _n, center in clusters[:2])   # 取主导两簇，左→右


def _assign(nums, centers):
    """把一行内的数字按 x 归到最近列，返回 {列索引: 数值}。"""
    result = {}
    for w in nums:
        col = min(range(len(centers)), key=lambda i: abs(w["x0"] - centers[i]))
        result[col] = float(w["text"].replace(",", ""))
    return result


def parse_statement(pdf_path, json_path, statement, force=False):
    """解析一张报表为 {header, rows}，rows=[label, [col0, col1]]；命中 JSON 缓存直接读回。"""
    if not force and os.path.exists(json_path) and os.path.getsize(json_path) > 0:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        log.info("复用表格缓存 %s", json_path)
        return data

    data = _parse(pdf_path, statement)
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    log.info("已缓存表格 %s（%d 行）", json_path, len(data["rows"]))
    return data


def _parse(pdf_path, statement):
    with pdfplumber.open(pdf_path) as pdf:
        # 收集本报表的词行：从本表标题起、到下一张报表标题止（本表标题可能不是页首，
        # 下一标题可能与本表数据同页，故用 active 标志精确定界）。
        lines = []
        active = False
        stopped = False
        for pi in range(statement["start"], statement["end"] + 1):
            if pi >= len(pdf.pages):
                break
            for line in _group_by_line(pdf.pages[pi].extract_words()):
                text = "".join(w["text"] for w in line).strip()
                if segment.TITLE_RE.match(text):
                    if not active:
                        active = True   # 本表标题，跳过该行
                        continue
                    stopped = True      # 下一张报表标题，停止
                    break
                if active:
                    lines.append(line)
            if active and not stopped:
                lines.append(None)   # 分页哨兵：禁止跨页合并逻辑行
            if stopped:
                break

    centers = _column_centers([w for line in lines if line for w in line])
    rows = []

    def split_nums(line):
        nums = [w for w in line if NUMBER_RE.match(w["text"])]
        label = "".join(w["text"] for w in line if not NUMBER_RE.match(w["text"])).strip()
        return label, nums

    i = 0
    while i < len(lines):
        line = lines[i]
        if line is None:          # 分页哨兵
            i += 1
            continue
        text = " ".join(w["text"] for w in line)
        if _is_noise(text):
            i += 1
            continue
        label, nums = split_nums(line)

        # 长标签换行：标签行无数字、紧邻同页下一物理行为纯数字（无标签）时，合并为同一逻辑行
        if not nums and label and i + 1 < len(lines) and lines[i + 1] is not None:
            nxt_label, nxt_nums = split_nums(lines[i + 1])
            if nxt_nums and not nxt_label:
                nums = nxt_nums
                i += 1  # 消费该纯数字行

        if not label and not nums:
            i += 1
            continue
        assigned = _assign(nums, centers) if centers else {}
        rows.append([label, [assigned.get(0), assigned.get(1)]])
        i += 1

    return {"header": None, "rows": rows}