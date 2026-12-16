"""8 写回 Excel：一 sheet 一公司、行 = 指标、列 = 年份；存量科目拆期初/期末/平均三行。"""
import os

import openpyxl

from .log import get_logger

log = get_logger("extractor.writer")


def write_company(target_xlsx, sheet_name, metric_order, records, force=False):
    """records: list[dict{year, metric, value}]（value 为 None 的记录会被跳过）。

    表结构：A1='指标'，B1..=年份(升序)；A 列(2..)=指标名；网格填值。
    """
    if os.path.exists(target_xlsx):
        wb = openpyxl.load_workbook(target_xlsx)   # 保留已有各公司 sheet
    else:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)                        # 仅新建时删除默认空表

    ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(sheet_name)

    years = sorted({r["year"] for r in records})
    metrics = list(metric_order)

    # 第 1 行：年份表头
    ws["A1"] = "指标"
    year_col = {}
    for j, y in enumerate(years, start=2):
        ws.cell(row=1, column=j, value=y)
        year_col[y] = j

    # 指标行：查已存在 / 新建（严格按 metric_order 顺序）
    existing = {}
    for i in range(2, ws.max_row + 1):
        v = ws.cell(row=i, column=1).value
        if v is not None:
            existing[str(v)] = i
    next_row = ws.max_row + 1
    metric_row = {}
    for m in metrics:
        if m in existing:
            metric_row[m] = existing[m]
        else:
            metric_row[m] = next_row
            ws.cell(row=next_row, column=1, value=m)
            next_row += 1

    # 写值（None 跳过，避免覆盖/写空）
    written = 0
    for r in records:
        if r["value"] is None:
            continue
        row = metric_row.get(r["metric"])
        col = year_col.get(r["year"])
        if row is None or col is None:
            continue
        cell = ws.cell(row=row, column=col)
        if cell.value is not None and not force:
            continue
        cell.value = r["value"]
        written += 1

    wb.save(target_xlsx)
    log.info("已写 sheet=%s：%d 个指标行、%d 个年份、写入 %d 个值", sheet_name, len(metrics), len(years), written)
    return wb