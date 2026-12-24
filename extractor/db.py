"""SQLite 导出：建库、从配置同步公司/指标字典、按年报写入事实。设计见 docs/sqlite-export.md。

- 表结构在 db_schema.sql（逐列中文注释），init_db() 按 PRAGMA user_version 建库，重复执行幂等；
- seed_from_config()：公司/指标以配置为准 upsert，码（company_code / metric_code）不变，主键稳定；
- write_report_facts()：写一份年报的事实。默认 ON CONFLICT DO NOTHING（重复跑不覆盖）；
  force=True 时在同一事务内先删本报告范围内的旧事实再整批插入（顺带清理陈旧行）。
"""
import datetime as dt
import os
import sqlite3

from .log import get_logger

log = get_logger("extractor.db")

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "db_schema.sql")
SCHEMA_VERSION = 1
REPORT_TYPE = "annual"            # 目前只处理年报
CONSOLIDATION = "consolidated"    # 只取合并口径

# 来源报表名 -> metric.statement_type
_STATEMENT_TYPES = {"合并资产负债表": "balance_sheet", "合并利润表": "income_statement",
                    "合并现金流量表": "cash_flow"}

# 插入事实；唯一键冲突（已有值）时不做任何事
_INSERT_FACT = """
INSERT INTO financial_fact (
  company_id, report_year, report_type, market, accounting_standard, currency, unit_scale,
  consolidation, metric_id, period_start_date, period_end_date, period_role, value_num, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (company_id, report_year, report_type, market, accounting_standard,
             currency, metric_id, consolidation, period_end_date) DO NOTHING
"""

# 报告范围：--force 时删除该范围内全部旧事实
_DELETE_SCOPE = """
DELETE FROM financial_fact
WHERE company_id = ? AND report_year = ? AND report_type = ? AND market = ?
  AND accounting_standard = ? AND currency = ? AND consolidation = ?
"""

_COUNT_SCOPE = """
SELECT COUNT(*) FROM financial_fact
WHERE company_id = ? AND report_year = ? AND report_type = ? AND market = ?
  AND accounting_standard = ? AND currency = ? AND consolidation = ?
"""


def connect(path):
    """打开/新建数据库：外键约束、WAL、忙等待；父目录不存在则创建。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    log.info("已连接数据库：%s", path)
    return conn


def init_db(conn):
    """按 db_schema.sql 建表/建视图；PRAGMA user_version 已是当前版本则跳过。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        log.info("数据库结构已是版本 %d，跳过建表", version)
        return
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    log.info("已初始化数据库结构（版本 %d）：%s", SCHEMA_VERSION, SCHEMA_PATH)


def statement_type_of(statement_name):
    """科目的来源报表名 -> metric.statement_type（附注明细表一律 notes）。"""
    return _STATEMENT_TYPES.get(statement_name, "notes")


def seed_from_config(conn, companies_cfg, subjects):
    """以配置为准同步 company / metric 字典（码不变，名称等属性更新；不动事实表）。

    companies_cfg：target_schema.yaml 的 companies；subjects：subject_dict.yaml 的 subjects。
    未配置 code 的公司/科目跳过并记 warning。返回 (公司数, 指标数)。
    """
    now = _now()
    n_company = n_metric = 0
    with conn:
        for name, c in (companies_cfg or {}).items():
            if not (c or {}).get("code"):
                log.warning("公司 %s 未配置 code，不写入 company 表", name)
                continue
            conn.execute(
                """INSERT INTO company (company_code, legal_name_zh, legal_name_en, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (company_code) DO UPDATE SET
                     legal_name_zh = excluded.legal_name_zh,
                     legal_name_en = excluded.legal_name_en,
                     updated_at = excluded.updated_at""",
                (c["code"], name, c.get("name_en"), now, now),
            )
            n_company += 1
        for name, subj in (subjects or {}).items():
            if not subj.get("code"):
                log.warning("科目 %s 未配置 code，不写入 metric 表", name)
                continue
            period_kind = subj.get("period_kind")
            if period_kind not in ("instant", "duration"):
                log.error("科目 %s 的 period_kind=%r 非法（instant/duration），不写入 metric 表", name, period_kind)
                continue
            conn.execute(
                """INSERT INTO metric (metric_code, name_zh, name_en, statement_type, period_kind, measurement_basis)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (metric_code) DO UPDATE SET
                     name_zh = excluded.name_zh,
                     name_en = excluded.name_en,
                     statement_type = excluded.statement_type,
                     period_kind = excluded.period_kind,
                     measurement_basis = excluded.measurement_basis""",
                (subj["code"], subj.get("target", name), subj.get("name_en", subj["code"]),
                 statement_type_of(subj.get("statement", "")), period_kind,
                 subj.get("measurement_basis", "reported")),
            )
            n_metric += 1
    log.info("已同步字典：公司 %d 家、指标 %d 个", n_company, n_metric)
    return n_company, n_metric


def period_dates(report_year, period_role, period_kind, fiscal_year_end):
    """推导一条事实的 (period_start_date, period_end_date)。

    - 年结日 fiscal_year_end 形如 '12-31' / '03-31'；current/closing 用年报年度的年结日，prior/opening 用上一年；
    - 时点指标（instant）：起始日写 '' 哨兵；
    - 期间指标（duration）：起始日 = 上一年结日的次日（12-31 年结即 1 月 1 日）。
    """
    mm, dd = (int(x) for x in fiscal_year_end.split("-"))
    end_year = report_year - 1 if period_role in ("prior", "opening") else report_year
    try:
        end = dt.date(end_year, mm, dd)
    except ValueError:
        raise ValueError(f"无效的年结日：{fiscal_year_end!r}（应为 MM-DD）")
    if period_kind != "duration":
        return "", end.isoformat()
    start = dt.date(end_year - 1, mm, dd) + dt.timedelta(days=1)
    return start.isoformat(), end.isoformat()


def write_report_facts(conn, company_cfg, report_ctx, records, force=False):
    """写入一份年报的事实。

    company_cfg：cfg.company_db_config() 的结果（需含 code）；
    report_ctx：{report_year, market, accounting_standard, currency, unit_scale, fiscal_year_end}；
    records：管线产出的记录（需含 metric_code / period_role / value）。
    返回 {"inserted", "skipped", "deleted", "skipped_role", "skipped_code"}。
    """
    result = {"inserted": 0, "skipped": 0, "deleted": 0, "skipped_role": 0, "skipped_code": 0}
    company_id = conn.execute(
        "SELECT company_id FROM company WHERE company_code = ?", (company_cfg["code"],)
    ).fetchone()
    if company_id is None:
        log.error("company 表中不存在公司码 %s，请先 seed", company_cfg["code"])
        return result
    company_id = company_id[0]

    metrics = {code: (mid, kind) for code, mid, kind in conn.execute(
        "SELECT metric_code, metric_id, period_kind FROM metric")}

    year = int(report_ctx["report_year"])
    unit_scale = int(report_ctx["unit_scale"])
    scope = (company_id, year, REPORT_TYPE, report_ctx["market"], report_ctx["accounting_standard"],
             report_ctx["currency"], CONSOLIDATION)
    now = _now()

    rows = []
    for r in records:
        if r.get("period_role") == "average":
            result["skipped_role"] += 1          # 平均不落库，由期初/期末计算
            continue
        code = r.get("metric_code")
        if not code:
            result["skipped_code"] += 1
            continue
        if code not in metrics:
            log.warning("%s@%d：指标码 %s 不在 metric 表中，跳过", company_cfg["code"], year, code)
            continue
        mid, period_kind = metrics[code]
        start, end = period_dates(year, r["period_role"], period_kind, report_ctx["fiscal_year_end"])
        rows.append((company_id, year, REPORT_TYPE, report_ctx["market"], report_ctx["accounting_standard"],
                     report_ctx["currency"], unit_scale, CONSOLIDATION, mid, start, end,
                     r["period_role"], r["value"] * unit_scale, now))

    with conn:                                    # 删除 + 插入在同一事务内
        if force:
            result["deleted"] = conn.execute(_DELETE_SCOPE, scope).rowcount
        before = conn.execute(_COUNT_SCOPE, scope).fetchone()[0]
        conn.executemany(_INSERT_FACT, rows)
        after = conn.execute(_COUNT_SCOPE, scope).fetchone()[0]
    result["inserted"] = after - before
    result["skipped"] = len(rows) - result["inserted"]

    log.info("已写入 SQLite：%s %d 年报 新增 %d 条、已存在跳过 %d 条、删除旧事实 %d 条、平均/无码跳过 %d/%d 条",
             company_cfg["code"], year, result["inserted"], result["skipped"], result["deleted"],
             result["skipped_role"], result["skipped_code"])
    return result


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")
