"""管线：单公司全流程提取（PDF→文本→分节→重建→匹配→取数→写 Excel）。"""
import os
import re

from . import aggregate, config as cfg, match, pdf_to_text, reconstruct, segment
from .log import get_logger
from .writer import write_company

log = get_logger("extractor.pipeline")

YEAR_RE = re.compile(r"(20\d{2})")


def parse_year(filename):
    m = YEAR_RE.search(filename)
    return int(m.group(1)) if m else None


def expand_metric_order(subjects):
    """按 subject_dict 顺序，把存量科目展开为 期初/期末/平均 三个指标行。"""
    order = []
    for subj in subjects.values():
        if subj.get("values") and subj["values"][0] == "本年":
            order.append(subj["target"])
        else:
            for suffix in ["期初", "期末", "平均"]:
                order.append(subj["target"] + "_" + suffix)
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
                stmt = segment.find_statement(statements, "合并", statement_name)
                if stmt is None:
                    log.warning("%s@%d：未找到报表 合并%s", company, year, statement_name)
                    parsed_cache[statement_name] = None
                else:
                    json_path = os.path.join(json_dir, f"{base}_{statement_name}.json")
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
        write_company(target_xlsx, sheet_name, metric_order, records, force=force)
    return records