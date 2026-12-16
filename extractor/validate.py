"""7 校验与标定：类型/量级校验 + 与期望值（如《财务指标.xlsx》）对账。"""
from .log import get_logger

log = get_logger("extractor.validate")


def validate_record(metric, value):
    """返回错误信息列表（空串表示无错）。"""
    if value is None:
        return []
    if not isinstance(value, (int, float)):
        return [f"{metric} 非数值：{value!r}"]
    return []


def compare(results, expected, tol=0.01):
    """results = {(metric, year): got}；expected = {(metric, year): exp}。返回差异列表。"""
    diffs = []
    for key, got in results.items():
        if got is None:
            continue
        exp = expected.get(key)
        if exp is not None and abs(got - exp) > tol:
            diffs.append((key, got, exp))
            log.warning("标定差异 %s: 提取=%.2f 期望=%.2f", key, got, exp)
    log.info("标定：比对 %d 项，差异 %d 项", len(results), len(diffs))
    return diffs