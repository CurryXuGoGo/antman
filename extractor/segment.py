"""6.2 报表分节：用报表标题定位各张报表及页码范围（合并 vs 母公司）。"""
import re

from .log import get_logger

log = get_logger("extractor.segment")

# 行首即标题（可带编号前缀，如 "1、合并资产负债表"）
TITLE_RE = re.compile(
    r"^\s*\d*[、.]?\s*(合并|母公司)(资产负债表|利润表|现金流量表|所有者权益变动表)\s*$"
)


def detect_statements(pages):
    """扫描各页，返回按出现顺序排列的报表列表 [{kind,name,start,end}]（页码为 0-based 索引）。

    只记录每张报表的首次出现，从而自动忽略后文「附注」里重复出现的报表名。
    """
    seen = {}
    order = []
    for i, text in enumerate(pages):
        for ln in (text or "").split("\n"):
            m = TITLE_RE.match(ln.strip())
            if m:
                key = (m.group(1), m.group(2))
                if key not in seen:
                    seen[key] = i
                    order.append(key)

    statements = []
    for idx, key in enumerate(order):
        start = seen[key]
        # end 含拢到下一张报表标题所在的页（该页前一段仍可能属于本表），
        # 由 reconstruct 在遇到下一标题行时停止，以处理“下一张报表与本表同页”的密集排版。
        end = seen[order[idx + 1]] if idx + 1 < len(order) else len(pages) - 1
        statements.append({"kind": key[0], "name": key[1], "start": start, "end": end})

    log.info(
        "识别到 %d 张报表：%s",
        len(statements),
        [(s["kind"] + s["name"], s["start"] + 1, s["end"] + 1) for s in statements],
    )
    return statements


def find_statement(statements, kind, name):
    for s in statements:
        if s["kind"] == kind and s["name"] == name:
            return s
    return None