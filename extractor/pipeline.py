"""管线：单公司全流程提取（PDF→文本→分节→重建→匹配→取数→写 Excel）。"""
import os
import re

import openpyxl

from . import aggregate, config as cfg, match, notes_table, pdf_to_text, reconstruct, segment
from .log import get_logger
from .writer import write_by_year, write_company

log = get_logger("extractor.pipeline")

YEAR_RE = re.compile(r"(20\d{2})")


def parse_year(filename):
    m = YEAR_RE.search(filename)
    return int(m.group(1)) if m else None


def expand_metric_order(subjects):
    """按 subject_dict 顺序展开指标行：流量科目 1 行；存量科目按 values 列出的项（期初/期末/平均）各 1 行。"""
    order = []
    for subj in subjects.values():
        values = subj.get("values", [])
        if values and values[0] == "本年":
            order.append(subj["target"])
        else:
            for item in values:
                order.append(subj["target"] + "_" + item)
    return order


def extract_company(company, years=None, force=False, write=True):
    """提取某公司各年年报数据，按需写入目标 Excel；返回 records list。"""
    t = cfg.target()
    subjects = cfg.subjects()
    source_root = t["paths"]["source_root"]
    target_xlsx = t["paths"]["target_xlsx"]
    sheet_name = t["companies"].get(company, {}).get("sheet", company)

    pdf_dir = os.path.join(source_root, company, "PDF")
    txt_dir = os.path.join(source_root, company, "TXT")
    json_dir = os.path.join(source_root, company, "JSON")

    if not os.path.isdir(pdf_dir):
        log.error("源目录不存在：%s", pdf_dir)
        return []

    metric_order = expand_metric_order(subjects)
    # 附注明细表的已知行名（归一化）：用于折行/竖排标签的归属判断
    notes_cfg = cfg.notes_tables()
    known_labels = {match.match_key("合计")}
    for subj in subjects.values():
        if subj.get("statement") in notes_cfg:
            known_labels.update(match.match_key(r) for r in subj.get("row", []))
    records = []

    files = sorted(fn for fn in os.listdir(pdf_dir)
                   if fn.lower().endswith(".pdf") and "年报" in fn)
    log.info("公司 %s：发现 %d 个年报 PDF", company, len(files))

    for fn in files:
        year = parse_year(fn)
        if year is None or (years and year not in years):
            continue

        pdf_path = os.path.join(pdf_dir, fn)
        txt_path = os.path.join(txt_dir, os.path.splitext(fn)[0] + ".txt")
        base = os.path.splitext(fn)[0]

        pages = pdf_to_text.pdf_to_text(pdf_path, txt_path, force=force)
        statements = segment.detect_statements(pages)

        # 每张合并报表只解析一次（带 JSON 缓存），供多个科目复用
        parsed_cache = {}

        def get_parsed(statement_name):
            if statement_name not in parsed_cache:
                json_path = os.path.join(json_dir, f"{base}_{statement_name}.json")
                notes_cfg = cfg.notes_tables().get(statement_name)
                if notes_cfg:
                    table_cfg = dict(notes_cfg, name=statement_name)
                    # 附注明细表（如 存货分类）：按标题在附注中定位，按坐标重建
                    start = notes_table.find_table_start(pages, table_cfg)
                    if start is None:
                        log.warning("%s@%d：未定位附注表 %s", company, year, statement_name)
                        parsed_cache[statement_name] = None
                    else:
                        parsed_cache[statement_name] = notes_table.parse_notes_table(
                            pdf_path, json_path, pages, start, table_cfg, known_labels, force=force
                        )
                else:
                    stmt = segment.find_statement(statements, "合并", statement_name)
                    if stmt is None:
                        log.warning("%s@%d：未找到报表 合并%s", company, year, statement_name)
                        parsed_cache[statement_name] = None
                    else:
                        parsed_cache[statement_name] = reconstruct.parse_statement(
                            pdf_path, json_path, stmt, force=force
                        )
            return parsed_cache[statement_name]

        for subject_name, subj in subjects.items():
            eff = cfg.resolve_effective(subject_name, subj, company, year)
            if not eff.get("present", True):
                continue  # 该年份报表无此行（旧准则）-> 留空，不报错

            _, statement_name = cfg.statement_kind_and_name(subj)
            parsed = get_parsed(statement_name)
            if parsed is None:
                continue

            row = match.find_row(parsed["rows"], eff["row"])
            if row is None:
                log.warning("%s@%d：科目 %s 行 %r 未命中", company, year, subject_name, eff["row"])
                continue

            got = aggregate.aggregate(subj, row[1])
            for metric, value in got.items():
                if value is not None:
                    records.append({"year": year, "metric": metric, "value": value})
                log.info("提取 %s@%d %s = %s", company, year, metric, value)

    if write:
        by_year_xlsx = t["paths"].get("target_xlsx_by_year")
        # 公式格（如手加的 ROCE 行）的缓存值在 write_company 重新保存后会丢失，须在保存前读取
        cached_wb = None
        if by_year_xlsx and os.path.exists(target_xlsx):
            cached_wb = openpyxl.load_workbook(target_xlsx, data_only=True)

        wb = write_company(target_xlsx, sheet_name, metric_order, records, force=force)

        # 按年镜像：主文件写完后由其整体重建（未配置则跳过，兼容其它数据集的 config）
        if by_year_xlsx:
            write_by_year(wb, by_year_xlsx, cfg.company_sheet_names(), cached_wb)
        else:
            log.info("未配置 paths.target_xlsx_by_year，跳过生成按年文件")
    return records