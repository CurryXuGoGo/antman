"""6.6 取值与计算：把匹配行按列顺序取到的数值，换算为目标行值。

- 流量科目 values=[本年]        -> 一个值：{target}
- 存量科目 values=[期初,期末,平均] -> 三个值：{target}_期初 / _期末 / _平均
- 存量科目 values=[期初,期末]     -> 两个值：{target}_期初 / _期末（按 values 列出的项逐个输出）
列顺序：资产负债表（及附注明细表）col0=期末、col1=期初；利润表/现金流量表 col0=本年、col1=上年。
"""
from .log import get_logger

log = get_logger("extractor.aggregate")


def aggregate(subject, values_list):
    result = {}
    values = subject.get("values", [])

    if values and values[0] == "本年":
        result[subject["target"]] = values_list[0] if len(values_list) > 0 else None
    elif "期末" in values or "期初" in values:
        # 存量表：左列=期末，右列=期初
        end = values_list[0] if len(values_list) > 0 else None
        begin = values_list[1] if len(values_list) > 1 else None
        if "期初" in values:
            result[subject["target"] + "_期初"] = begin
        if "期末" in values:
            result[subject["target"] + "_期末"] = end
        if "平均" in values:
            result[subject["target"] + "_平均"] = (
                (begin + end) / 2 if (begin is not None and end is not None) else None
            )
    else:
        log.warning("未知取值口径：subject=%s values=%s", subject.get("subject_name"), values)

    return result