-- antman SQLite 导出：3 张表 + 2 个视图。设计说明见 docs/sqlite-export.md。
-- 由 extractor/db.py::init_db() 执行；PRAGMA user_version = 1 时跳过（重复执行幂等）。

-- ============================================================
-- 1. company：公司字典（每个法律实体一行）
-- ============================================================
CREATE TABLE IF NOT EXISTS company (
  company_id       INTEGER PRIMARY KEY,                 -- 代理主键
  company_code     TEXT NOT NULL UNIQUE,                -- 内部稳定业务码，如 CN_000568 / HK_00700；唯一、永不复用、不随股票代码变更
  legal_name_zh    TEXT NOT NULL,                       -- 中文简称（配置 target_schema.yaml 里的公司名），仅用于展示
  legal_name_en    TEXT,                                -- 英文名（配置 name_en），仅用于展示
  created_at       TEXT NOT NULL,                       -- 创建时间（ISO 8601）
  updated_at       TEXT NOT NULL                        -- 最近更新时间（ISO 8601）
);

-- ============================================================
-- 2. metric：指标字典（每个指标一行，码永久稳定）
-- ============================================================
CREATE TABLE IF NOT EXISTS metric (
  metric_id         INTEGER PRIMARY KEY,                 -- 代理主键
  metric_code       TEXT NOT NULL UNIQUE,                -- 指标英文名（配置 subject_dict.yaml 的 code），snake_case，永久稳定，不带口径/单位/年份后缀
  name_zh           TEXT NOT NULL,                       -- 规范中文名（Excel 行名，如 存货_原材料）
  name_en           TEXT NOT NULL,                       -- 英文可读名（配置 name_en）
  statement_type    TEXT NOT NULL,                       -- 来源报表：balance_sheet=资产负债表 / income_statement=利润表 / cash_flow=现金流量表 / notes=附注明细表
  period_kind       TEXT NOT NULL,                       -- instant=时点值（期初/期末）/ duration=期间值（本年发生额）
  measurement_basis TEXT NOT NULL DEFAULT 'reported'     -- 计量口径：reported=主报表原值 / carrying_amount=附注明细的账面价值
);

-- ============================================================
-- 3. financial_fact：事实长表（一行 = 某公司某年报中某指标在某期间的一个值）
-- ============================================================
CREATE TABLE IF NOT EXISTS financial_fact (
  fact_id             INTEGER PRIMARY KEY,                              -- 代理主键
  company_id          INTEGER NOT NULL REFERENCES company(company_id),  -- 哪家公司（company.company_id）
  report_year         INTEGER NOT NULL,                                 -- 哪一年的年报，如 2025（不是数据对应的期间，见 period_end_date）
  report_type         TEXT NOT NULL DEFAULT 'annual',                   -- 报告类型：annual=年报 / interim=中期报告
  market              TEXT NOT NULL DEFAULT 'A',                        -- market=A 股年报 / H 股年报
  accounting_standard TEXT NOT NULL DEFAULT 'CAS',                      -- 会计准则：CAS / IFRS / HKFRS
  currency            TEXT NOT NULL DEFAULT 'CNY',                      -- 报表币种，ISO 4217（CNY / HKD …）
  unit_scale          INTEGER NOT NULL DEFAULT 1,                       -- 报表原始单位换算到基础单位（元）的倍数：元=1、千元=1000、万元=10000、百万元=1000000
  consolidation       TEXT NOT NULL DEFAULT 'consolidated',             -- consolidation=合并口径 / parent=母公司口径
  metric_id           INTEGER NOT NULL REFERENCES metric(metric_id),    -- 哪个指标（metric.metric_id）
  period_start_date   TEXT NOT NULL DEFAULT '',                         -- 数据对应期间的起点（YYYY-MM-DD）；时点指标写 '' 哨兵（NOT NULL 便于唯一键判重）
  period_end_date     TEXT NOT NULL,                                    -- 数据对应期间的终点（YYYY-MM-DD），如 2025-12-31；2025 年报的期初为 2024-12-31
  period_role         TEXT NOT NULL,                                    -- 该值在年报中的哪一列：current=本年 / prior=上年 / closing=期末 / opening=期初（查询便利列，不进唯一键）
  value_num           REAL NOT NULL,                                    -- 值，已按 unit_scale 归一化到基础单位（元）
  updated_at          TEXT NOT NULL,                                    -- 写入时间（ISO 8601）
  -- 唯一键：同一公司、同一年报、同一报告类型/市场/准则/币种、同一指标、同一合并口径、同一期间终点只允许一行。
  -- period_role 可由 period_end_date 与 report_year 推导，故不进键；measurement_basis / period_kind 是指标属性，在 metric 表。
  UNIQUE (company_id, report_year, report_type, market, accounting_standard,
          currency, metric_id, consolidation, period_end_date)
);

-- 按公司+年报取整份报告
CREATE INDEX IF NOT EXISTS idx_fact_company_year ON financial_fact(company_id, report_year);
-- 按指标+期间终点做时间序列 / 跨公司对比
CREATE INDEX IF NOT EXISTS idx_fact_metric_date ON financial_fact(metric_id, period_end_date);

-- ============================================================
-- 4. 视图
-- ============================================================
-- 查询用扁平视图：事实 + 公司码/简称 + 指标码/中英文名/时点期间/口径，日常查询直接用它
CREATE VIEW IF NOT EXISTS v_fact_export AS
SELECT c.company_code, c.legal_name_zh,
       m.metric_code, m.name_zh, m.name_en, m.period_kind, m.measurement_basis,
       f.report_year, f.report_type, f.market, f.accounting_standard,
       f.consolidation, f.period_start_date, f.period_end_date,
       f.period_role, f.value_num, f.currency, f.unit_scale
FROM financial_fact f
JOIN company c ON c.company_id = f.company_id
JOIN metric m ON m.metric_id = f.metric_id;

-- 同一经济期间的最新版本（跨年报重述）：按公司/指标/口径/期间/市场/准则/币种分组，取 report_year 最新的一行。
-- 例：2024 年报的 closing 与 2025 年报的 opening 同为 2024-12-31，此视图返回 2025 年报的那一行。
-- measurement_basis、period_kind 是指标属性，metric_id 已隐含，无需再分区。
CREATE VIEW IF NOT EXISTS v_fact_latest AS
SELECT * FROM (
  SELECT f.*, ROW_NUMBER() OVER (
    PARTITION BY f.company_id, f.metric_id, f.consolidation,
                 f.period_start_date, f.period_end_date,
                 f.market, f.accounting_standard, f.currency
    ORDER BY f.report_year DESC, f.fact_id DESC
  ) AS rn
  FROM financial_fact f
) ranked
WHERE rn = 1;
