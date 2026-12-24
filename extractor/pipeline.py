"""管线：单公司全流程提取（PDF→文本→分节→重建→匹配→取数→写 Excel / SQLite）。"""
import os
import re

import openpyxl

from . import aggregate, config as cfg, db, match, notes_table, pdf_to_text, reconstruct, segment
from .log import get_logger
from .writer import write_by_year, write_company

log = get_logger("extractor.pipeline")

YEAR_RE = re.compile(r"(20\d{2})")

# 报表页首的金额单位标注 -> 换算到元的倍数（用于与配置 unit_scale 核对）
UNIT_SCALE = {"元": 1, "千元": 1000, "万元": 10000, "百万元": 1000000, "亿元": 100000000}
UNIT_RE = re.compile(r"单位[:：]\s*(?:人民币)?\s*(元|千元|万元|百万元|亿元)")

# aggregate 输出指标名的后缀 -> period_role（无后缀即 target 本身 -> 本年）
_PERIOD_ROLE = {"本年": "current", "期初": "opening", "期末": "closing", "平均": "average"}


def parse_year(filename):
    m = YEAR_RE.search(filename)
    return int(m.group(1)) if m else None


def period_role_of(subj, metric):
    """由 aggregate 输出的指标名推导 period_role：等于 target -> current；否则按后缀。"""
    if metric == subj.get("target"):
        return "current"
    for suffix, role in _PERIOD_ROLE.items():
        if metric.endswith("_" + suffix):
            return role
    log.warning("指标名 %r 无法推导 period_role（target=%r），按 current 处理", metric, subj.get("target"))
    return "current"


def detect_unit_scale(pages, statements):
    """从合并报表所在页的页首读取「单位：元/千元/…」对应倍数；读不到返回 None（不告警）。"""
    for stmt in statements:
        if stmt["kind"] != "合并":
            continue
        text = pages[stmt["start"]] if stmt["start"] < len(pages) else ""
        found = UNIT_RE.findall(text or "")
        if found:
            return UNIT_SCALE[found[-1]]    # 同页多次出现时取最后者（紧邻报表标题的那一处）
    return None


def resolve_db_path(cli_db, no_db):
    """合成实际 SQLite 路径：--no-db 优先，其次 --db，最后配置 paths.database；None 表示不导出。"""
    if no_db:
        return None
    return cli_db or cfg.database_path()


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


def extract_company(company, years=None, force=False, write=True, db_path=None, strict_db=False):
    """提取某公司各年年报数据，按需写入目标 Excel 与 SQLite；返回 records list。

    write=False：既不写 Excel 也不写库。db_path：SQLite 文件（None 则不导出）；
    strict_db：写库失败时抛错（默认只记 error 日志，不影响 Excel）。
    """
    t = cfg.target()
    subjects = cfg.subjects()
    source_root = t["paths"]["source_root"]
    target_xlsx = t["paths"]["target_xlsx"]
    sheet_name = t["companies"].get(company, {}).get("sheet", company)
    company_cfg = cfg.company_db_config(company)     # 公司码 + 报告上下文（市场/准则/币种/单位/年结日）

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

        # 报表金额单位与配置核对：不一致只告警，以配置为准（写库时按配置 unit_scale 归一化）
        detected_scale = detect_unit_scale(pages, statements)
        if detected_scale is not None and detected_scale != company_cfg["report"]["unit_scale"]:
            log.warning("%s@%d：报表页首单位为 ×%d，与配置 unit_scale=%d 不一致，以配置为准",
                        company, year, detected_scale, company_cfg["report"]["unit_scale"])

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
                    # Excel 只用 year/metric/value；其余为 SQLite 导出专用字段
                    records.append({"year": year, "metric": metric, "value": value,
                                    "metric_code": subj.get("code"),
                                    "period_role": period_role_of(subj, metric),
                                    "consolidation": db.CONSOLIDATION})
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

        # SQLite：Excel 保存成功后再写库；写库失败不回滚 Excel
        if db_path:
            write_database(db_path, company, company_cfg, records, force=force, strict_db=strict_db)
        else:
            log.info("未指定数据库（paths.database 为空或 --no-db），跳过 SQLite 导出")
    return records


def write_database(db_path, company, company_cfg, records, force=False, strict_db=False):
    """建库、同步字典，按年报分组写入事实。失败时记 error；strict_db=True 则抛出。"""
    try:
        conn = db.connect(db_path)
        try:
            db.init_db(conn)
            db.seed_from_config(conn, cfg.target().get("companies", {}), cfg.subjects())
            if not company_cfg["code"]:
                log.error("公司 %s 未配置 code，无法写入 SQLite", company)
                return
            by_year = {}
            for r in records:
                by_year.setdefault(r["year"], []).append(r)
            for year in sorted(by_year):
                report_ctx = dict(company_cfg["report"], report_year=year)
                db.write_report_facts(conn, company_cfg, report_ctx, by_year[year], force=force)
        finally:
            conn.close()
    except Exception as e:
        log.error("写入 SQLite 失败：%s（%s）", db_path, e)
        if strict_db:
            raise