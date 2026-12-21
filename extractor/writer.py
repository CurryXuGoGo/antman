"""8 写回 Excel：一 sheet 一公司、行 = 指标、列 = 年份；存量科目拆期初/期末/平均三行。

另提供按年镜像 write_by_year：由主工作簿整体重建「一 sheet 一年度、行 = 指标、列 = 公司」的工作簿。
"""
import os

import openpyxl

from .log import get_logger

log = get_logger("extractor.writer")


def _header_columns(ws):
    """读第 1 行表头 -> {表头值: 列号}（A1 为行名列标题，从第 2 列起；空表头跳过）。"""
    cols = {}
    for j in range(2, ws.max_column + 1):
        v = ws.cell(row=1, column=j).value
        if v is not None:
            cols[v] = j
    return cols


def _name_rows(ws):
    """读 A 列（第 2 行起）-> {名称(str): 行号}，空行跳过。"""
    rows = {}
    for i in range(2, ws.max_row + 1):
        v = ws.cell(row=i, column=1).value
        if v is not None:
            rows[str(v)] = i
    return rows


def _is_formula(v):
    """是否为公式单元格（普通公式 str 或数组公式 ArrayFormula）。"""
    return type(v).__name__ == "ArrayFormula" or (isinstance(v, str) and v.startswith("="))


def _mirror_value(ws, cached_ws, r, c):
    """取主文件 (r, c) 用于镜像的值：公式格不能转置复制，改取其缓存计算结果；无缓存则留空并告警。"""
    v = ws.cell(row=r, column=c).value
    if not _is_formula(v):
        return v
    cv = cached_ws.cell(row=r, column=c).value if cached_ws is not None else None
    if cv is None:
        log.warning("按年镜像：sheet %s %s 为公式且无缓存值，无法转置镜像，已留空", ws.title, ws.cell(row=r, column=c).coordinate)
    return cv


def write_company(target_xlsx, sheet_name, metric_order, records, force=False):
    """records: list[dict{year, metric, value}]（value 为 None 的记录会被跳过）。

    表结构：A1='指标'，B1..=年份（已有年列原位保留，新年份追加到末尾）；A 列(2..)=指标名；网格填值。
    """
    if os.path.exists(target_xlsx):
        wb = openpyxl.load_workbook(target_xlsx)   # 保留已有各公司 sheet
    else:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)                        # 仅新建时删除默认空表

    ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(sheet_name)

    years = sorted({r["year"] for r in records})
    metrics = list(metric_order)

    # 第 1 行：年份表头——只增不改。已有年列保持原位（其下数据不动），新年份追加到末尾；
    # 若按位置重写表头，插入中间年份时会把旧列数据贴错年份标签
    ws["A1"] = "指标"
    year_col = _header_columns(ws)
    next_col = max(year_col.values(), default=1) + 1
    new_years = []
    for y in years:
        if y not in year_col:
            ws.cell(row=1, column=next_col, value=y)
            year_col[y] = next_col
            next_col += 1
            new_years.append(y)
    if new_years:
        log.info("sheet=%s：追加年份列 %s", sheet_name, new_years)

    # 指标行：查已存在 / 新建（严格按 metric_order 顺序）
    existing = _name_rows(ws)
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


def write_by_year(company_wb, by_year_xlsx, company_sheets, cached_wb=None):
    """按年镜像：由主工作簿（一 sheet 一公司）整体重建「一 sheet 一年度」的工作簿并保存。

    company_wb：主工作簿（write_company 的返回值，或从 target_xlsx 读入）。
    company_sheets：公司列顺序（来自配置）；主工作簿中未注册的 sheet 按原顺序追加。
    cached_wb：以 data_only=True 读出的同一主工作簿，提供公式格的缓存计算结果（缺省无）。
    表结构：sheet 名 = 年份（升序）；A1='指标'；第 1 行 B 列起 = 公司 sheet 名；A 列(2..) = 指标名。
    每次整体重建（镜像语义），不做增量合并；数值格原样复制，公式格取缓存值，主文件中无该格则留空。
    """
    sheets = [s for s in company_sheets if s in company_wb.sheetnames]
    for s in company_wb.sheetnames:
        if s not in sheets:
            sheets.append(s)
            log.warning("按年镜像：sheet %s 未在 companies 注册，按原顺序追加为公司列", s)

    # 各公司 sheet 的表头列映射与指标行映射（只读一次，供所有年度 sheet 复用）
    src = [company_wb[s] for s in sheets]
    src_cached = [cached_wb[s] if cached_wb is not None and s in cached_wb.sheetnames else None for s in sheets]
    src_headers = [_header_columns(ws) for ws in src]
    src_rows = [_name_rows(ws) for ws in src]

    # 年份：各公司 sheet 第 1 行的 int 表头取并集
    years = set()
    for ws, headers in zip(src, src_headers):
        for v, j in headers.items():
            if isinstance(v, int):
                years.add(v)
            else:
                log.warning("按年镜像：sheet %s 第 1 行第 %d 列表头 %r 不是年份，已跳过", ws.title, j, v)

    # 指标行：按公司顺序取 A 列名称并集，按首次出现的顺序排列
    metrics = []
    for rows in src_rows:
        for name in rows:
            if name not in metrics:
                metrics.append(name)

    if not years or not metrics:
        log.warning("按年镜像：主工作簿无年份数据或无指标行，按年文件将为空：%s", by_year_xlsx)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)                        # 仅新建时删除默认空表
    for year in sorted(years):
        ws = wb.create_sheet(str(year))
        ws["A1"] = "指标"
        for j, name in enumerate(sheets, start=2):
            ws.cell(row=1, column=j, value=name)
        for i, m in enumerate(metrics, start=2):
            ws.cell(row=i, column=1, value=m)
            for j, (headers, rows) in enumerate(zip(src_headers, src_rows), start=2):
                r, c = rows.get(m), headers.get(year)
                if r is not None and c is not None:
                    v = _mirror_value(src[j - 2], src_cached[j - 2], r, c)
                    if v is not None:
                        ws.cell(row=i, column=j, value=v)

    try:
        wb.save(by_year_xlsx)
    except OSError as e:
        log.error("按年文件保存失败（可能正被 Excel 占用）：%s（%s）", by_year_xlsx, e)
        raise
    log.info("已重建按年文件：%s（%d 个年度 sheet、%d 家公司、%d 个指标行）",
             by_year_xlsx, len(years), len(sheets), len(metrics))
    return wb