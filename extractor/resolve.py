"""6.5 期间列解析：从表头确定各数值列的语义（期末/期初 或 本年/上年）。"""
import re

from .log import get_logger

log = get_logger("extractor.resolve")

BALANCE_SHEET = "资产负债表"


def extract_year(header):
    m = re.search(r"(20\d{2})年", header or "")
    if m:
        return int(m.group(1))
    return None


def columns_for(statement_name):
    """返回该报表数值列从左到右的语义。A股标准格式：资产负债表=期末/期初，其余=本年/上年。"""
    if statement_name == BALANCE_SHEET:
        return ["期末", "期初"]
    return ["本年", "上年"]