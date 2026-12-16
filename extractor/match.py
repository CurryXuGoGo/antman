"""6.4 行名匹配：归一化后精确匹配优先，前缀兜底，且必须唯一命中。

并处理「长标签换行」：当命中的标签行本身没有金额、且是被截断的长标签时（如
“三、营业利润（亏损以…填”），金额实际在下一行，向后查找紧邻的金额行取数；
而“应收票据”这类完整的空值行则不做向后查找，避免误取下一行的数。
"""
import re

from .log import get_logger

log = get_logger("extractor.match")

# 归一化：只保留中文字符、英文字母、数字；剔除所有标点/空格/全角变体
_NORM_RE = re.compile(r"[^0-9A-Za-z一-鿿]")
# 尾部中文脚注序号（如“固定资产（十一）”归一化后为“固定资产十一”）
_CN_NOTE_RE = re.compile(r"[一二三四五六七八九十百零〇]{1,3}$")
# 前缀脚注引用“章节号+序号”（如寒武纪的“七、61其中：营业收入”“七、4-应收票据”，归一化后“七61…”“七4…”）。
# 仅匹配“中文数字后紧跟阿拉伯数字”的形态，避免误伤“一、营业总收入”这类正文序号。
_CN_PREFIX_NOTE_RE = re.compile(r"^[一二三四五六七八九十百零〇]{1,3}[0-9][0-9\-]*")


def normalize_label(s):
    return _NORM_RE.sub("", s or "")


def match_key(s):
    """归一化并去掉前/后脚注引用。

    覆盖三种年报脚注形态：
    - 纯数字前后缀：'35其中：营业收入'、'固定资产10'；
    - 尾部中文序号：'固定资产（十一）'；
    - 前缀“章节号+序号”：'七、61其中：营业收入'、'七、4-应收票据'。
    """
    n = normalize_label(s)
    n = _CN_PREFIX_NOTE_RE.sub("", n)
    n = n.strip("0123456789")
    n = _CN_NOTE_RE.sub("", n)
    return n


def _has_value(vals):
    return any(v is not None for v in vals)


def _resolve_values(rows, i, truncated):
    """返回 (合并后标签, 数值列表)。标签无金额且为截断长标签时，向后取紧邻金额行。"""
    label, vals = rows[i]
    if _has_value(vals):
        return label, vals
    if truncated:
        for j in range(i + 1, min(i + 4, len(rows))):
            nlabel, nvals = rows[j]
            if _has_value(nvals):
                log.info("长标签换行：%r 的金额取自下一行", label)
                return label + nlabel, nvals
    return label, vals


def find_row(rows, candidates):
    """在 rows=[label, [col0, col1]] 中查找 candidates 命中的唯一行，返回 (label, 数值列表)。"""
    for cand in candidates:
        ncand = match_key(cand)
        if not ncand:
            continue
        # 1) 精确匹配（完整行名，已剔除脚注编号）
        exact = [i for i, (l, _v) in enumerate(rows) if match_key(l) == ncand and match_key(l)]
        if len(exact) == 1:
            i = exact[0]
            return _resolve_values(rows, i, truncated=False)
        keys = [match_key(l) for _i, (l, _v) in enumerate(rows)]

        # 2a) 正向前缀：行名以候选开头（候选是短前缀，如“三、营业利润”）
        fwd = [(i, rows[i][0]) for i, k in enumerate(keys) if k.startswith(ncand)]
        # 2b) 反向前缀：行名是候选全名被换行截断的“头部”（老窄版报表可能从中间折断）。
        #    取“行名为候选前缀、长度≥4”的行，优先带值者，再取最长前缀；要求唯一。
        if not fwd:
            bwd_all = [(i, k) for i, k in enumerate(keys) if len(k) >= 4 and ncand.startswith(k)]
            bwd_val = [(i, k) for i, k in bwd_all if _has_value(rows[i][1])]
            pool = bwd_val or bwd_all
            if pool:
                maxlen = max(len(k) for _i, k in pool)
                best = [(i, k) for i, k in pool if len(k) == maxlen]
                idxs = {i for i, _k in best}
                if len(idxs) == 1:
                    i = best[0][0]
                    return _resolve_values(rows, i, truncated=True)
                log.warning("行名 %r 头部前缀命中多处：%s", cand,
                            [rows[i][0] for i in idxs])
            return None
        hits = fwd
        if len(hits) == 1:
            i, l = hits[0]
            truncated = len(match_key(l)) != len(ncand)
            return _resolve_values(rows, i, truncated=truncated)
        log.warning("行名 %r 前缀命中 %d 处：%s", cand, len(hits), [l for _i, l in hits])
    return None