# SQLite 导出技术方案

> 状态：已实现（`extractor/db_schema.sql`、`extractor/db.py`、`extractor/pipeline.py::write_database`；测试 `tests/test_db.py`）  
> 最后更新：2026-12-23

## 使用

```bash
# 导出时写库：默认写配置 paths.database，也可用 --db 指定其他文件
./.venv/bin/python main.py --db /tmp/antman.db
./.venv/bin/python extract_one_company.py --company 泸州老窖 --years 2025
./.venv/bin/python main.py --no-db              # 本次不写库
./.venv/bin/python main.py --force              # 重解析 PDF，并重写该年报的旧事实
./.venv/bin/python main.py --strict-db          # 写库失败时抛错（默认只记日志）
./.venv/bin/python -m unittest tests/test_db.py # 单元测试
```

## 背景

antman 目前把年报 PDF 提取为 Excel：一公司一 sheet、行=指标、列=年份。pipeline 产出 `{year, metric, value}`。

本方案新增 SQLite 导出，目标是本地可查询、可跨公司/跨年度分析，并为未来 A 股 + 港股共用一套库做好准备；现有 Excel 输出保持不变。

已确认范围：

- 只导出引擎提取值，不做 Excel 回填、不导入手工行/公式；
- 公司用内部码唯一标识；
- 指标用内部 snake_case 英文码 + 中文/英文名；
- A 股与港股同库同表；
- 文件路径、PDF 哈希、页码等调试信息只写日志，不入库。

## 一、关键设计决策

### 1.1 公司唯一标识

- `company_id`：INTEGER 代理主键。
- `company_code`：内部稳定业务码，如 `CN_000568`、`HK_00700`；配置时人工指定，**唯一、永不复用、不随股票代码变更**。这就是公司的唯一业务标识。
- `legal_name_zh` / `legal_name_en`：只用于可读展示，不参与唯一性判断。
- 外部标识（USCC、LEI、ISIN、ticker）本期不入库；需要按这些代码反查时，再加一张 `company_identifier` 小表。
- A+H 同一法律实体建一条 `company`，事实表用 `market='A'/'H'` 区分；若 H 股发行人是另一法律实体，则建两条 `company`，本期不做 `parent_company_id` 关联。

### 1.2 指标英文名称

不存在同时覆盖 A 股和港股的现成统一规范：A 股监管用 CAS XBRL，港股用 IFRS/HKFRS Taxonomy，Wind/Choice 又有自己的字段码，三者定义和覆盖范围都不同。因此采用**内部规范 + 英文名**：

- `metric_code`：小写 snake_case、语义化、永久稳定；**不带口径/单位/年份/准则后缀**。
- `name_zh` / `name_en`：规范中文名、英文可读名。
- 报表原始行名、Excel 中文标签留在 `subject_dict.yaml`，不另建别名表；查询以 `metric_code` 为准。
- 如果以后要和 XBRL/Wind 对接，再加 `metric_concept` 映射表，本期不做。

示例：`revenue`、`operating_profit`、`accounts_receivable`、`inventories`、`contract_liabilities`、`net_cash_from_operating_activities`、`inventory_raw_materials`。

口径不进 code：Excel 的 `应收账款_期末` 在库中是 `accounts_receivable` + `period_role='closing'`；`_平均` 不落库，由期初/期末计算。

计量口径 `measurement_basis` 放在 **`metric` 表**而非事实表：当前每个指标只有一种口径（主报表科目为 `reported`，附注存货明细为 `carrying_amount`），它是指标的属性。若将来要同时提取同一项目的账面余额/跌价准备/账面价值，再把该列挪回事实表并加入唯一键。

### 1.3 A 股和港股同表

**可以，用长表（一行一个指标值）。** 事实表带 `market`、`accounting_standard`、`currency`、`unit_scale` 四个字段：

- 同一公司同一年度的 A 股年报和 H 股年报，分别写 `market='A'/'H'`、不同准则/币种，事实共存。
- `v_fact_latest` 按 `market + accounting_standard + currency` 分区取最新，互不覆盖。
- 宽表不合适：A/H 列稀疏、科目不同、币种不同、重述会互相覆盖。

### 1.4 怎么指定“2025 年报”

事实表直接存 `report_year`（年报年度，如 2025）。一个年报里的不同列用 `period_role` 区分：

| 年报中的列 | period_role | period_end_date 示例（12-31 年结） |
|---|---|---|
| 利润表/现金流量表“本年” | `current` | 2025-12-31 |
| 利润表/现金流量表“上年” | `prior` | 2024-12-31 |
| 资产负债表“期末” | `closing` | 2025-12-31 |
| 资产负债表“期初” | `opening` | 2024-12-31 |

查“泸州老窖 2025 年报的营业收入”：

```sql
SELECT f.value_num
FROM financial_fact f
JOIN company c ON c.company_id = f.company_id
JOIN metric m ON m.metric_id = f.metric_id
WHERE c.company_code = 'CN_000568'
  AND f.report_year = 2025
  AND f.report_type = 'annual'
  AND f.market = 'A'
  AND m.metric_code = 'revenue'
  AND f.period_role = 'current'
  AND f.consolidation = 'consolidated';
```

- 查“2025 年报应收账款期末”：把 `metric_code` 换成 `accounts_receivable`、`period_role` 换成 `closing`。
- 查“2025 年报期初”：`period_role='opening'`。
- A+H 公司加 `market`/`accounting_standard`/`currency` 过滤。
- 港股 3 月年结时 `period_end_date` 为 2025-03-31，但 `report_year` 仍是 2025，查询方式不变。
- “2025-12-31 的最新值（含后续年报重述）”：用 `v_fact_latest`，按 `period_end_date='2025-12-31'` 查。

### 1.5 其他关键细节

1. **`report_year` 与 `period_end_date` 分开**：`report_year` 是”哪一年的年报”，`period_end_date` 是”数据实际对应的日期”。2025 年报的期初是 2024-12-31 的事实。
   - `period_end_date` 标识**经济期间**，作用有三：① 跨年报对齐——2024 年报的 `closing` 与 2025 年报的 `opening` 同为 2024-12-31，`v_fact_latest` 据此取”某一时点的最新披露值”；② 参与唯一键——同一份年报内一个指标最多两个日期（期末/期初），键即唯一；③ 表达非 12-31 年结与未来的中期报告（如 2025-06-30）。
   - `period_role` 可由 `period_end_date` 的年份与 `report_year` 推导（相等→`current/closing`，少一年→`prior/opening`），因此**只作为查询便利列，不进唯一键**。
   - 仅当”永远只有年报且年结日固定”时才可去掉 `period_end_date`；考虑到港股年结与中期报告，保留。
   - 事实表不设 `period_kind`（时点/期间）：同一指标不会既是时点又是期间，它是指标属性，由 `metric.period_kind` 提供；时点指标的 `period_start_date` 写 `''`。
2. **重述不覆盖**：2025 年报的期末和 2026 年报的上年比较数都保留；`v_fact_latest` 取最新 `report_year`。查原始年报用 `report_year` 过滤。
3. **单位/币种**：`unit_scale` 记录报表原始单位（元=1、千元=1000、万元=10000、百万元=1000000）；`value_num` 统一归一化到基础单位。A 股默认 CNY/1，港股按配置，不做汇率换算。
4. **缺失 ≠ 0**：缺失不写 0；未找到报表/行只记日志。
5. **幂等**：唯一键 + `ON CONFLICT`；默认 `DO NOTHING`（与 Excel 非空不覆盖一致）；`--force` 时按“公司+年报+市场+准则+币种+合并口径”删除旧事实后整批重写，顺带清理陈旧行。
6. **平均不落库**：由 `period_role='closing'` 和 `'opening'` 两行计算，避免重述后平均失真。
7. **手工 Excel 行**：SQLite 只含提取值；Excel 手工行/公式不入库。
8. **SQLite 约束**：`foreign_keys=ON`、WAL、busy_timeout；唯一键列全部 NOT NULL（`period_start_date` 对存量指标用 `''` 哨兵，避免 NULL 不判重）；`PRAGMA user_version=1`。

## 二、表结构（3 张表）

### 2.1 `company`

```sql
CREATE TABLE company (
  company_id       INTEGER PRIMARY KEY,                 -- 代理主键
  company_code     TEXT NOT NULL UNIQUE,                -- 内部稳定业务码，如 CN_000568 / HK_00700；唯一、永不复用
  legal_name_zh    TEXT NOT NULL,                       -- 中文简称（配置里的公司名），仅用于展示
  legal_name_en    TEXT,                                -- 英文名，仅用于展示
  created_at       TEXT NOT NULL,                       -- 创建时间
  updated_at       TEXT NOT NULL                        -- 最近更新时间
);
```

### 2.2 `metric`（指标字典：每个指标一行，码永久稳定）

```sql
CREATE TABLE metric (
  metric_id         INTEGER PRIMARY KEY,                 -- 代理主键
  metric_code       TEXT NOT NULL UNIQUE,                -- 指标英文名，snake_case，永久稳定，不带口径/单位/年份
  name_zh           TEXT NOT NULL,                       -- 规范中文名
  name_en           TEXT NOT NULL,                       -- 英文可读名
  statement_type    TEXT,                                -- 来源报表：balance_sheet / income_statement / cash_flow / notes
  period_kind       TEXT NOT NULL,                       -- instant=时点值（期初期末）；duration=期间值（本年发生额）
  measurement_basis TEXT NOT NULL DEFAULT 'reported'     -- 计量口径：reported=主报表原值；carrying_amount=附注明细的账面价值
);
```

> `unit_type`、`metric_group`、`display_order`、`is_active` 不设：本期指标全为金额（`currency` + `unit_scale` 足够解释 `value_num`），分组用 `statement_type`，展示顺序由 `subject_dict.yaml` 决定，指标码永不复用故无需软删除。

### 2.3 `financial_fact`（事实长表：一行一个指标值）

```sql
CREATE TABLE financial_fact (
  fact_id             INTEGER PRIMARY KEY,                    -- 代理主键
  company_id          INTEGER NOT NULL REFERENCES company(company_id), -- 哪家公司
  report_year         INTEGER NOT NULL,                      -- 哪一年的年报，如 2025
  report_type         TEXT NOT NULL DEFAULT 'annual',        -- annual=年报 / interim=中期报告
  market              TEXT NOT NULL DEFAULT 'A',             -- A 股年报 / H 股年报
  accounting_standard TEXT NOT NULL DEFAULT 'CAS',           -- 会计准则：CAS / IFRS / HKFRS
  currency            TEXT NOT NULL DEFAULT 'CNY',           -- 币种，ISO 4217
  unit_scale          INTEGER NOT NULL DEFAULT 1,            -- 报表原始单位：元=1、千元=1000、万元=10000、百万元=1000000
  consolidation       TEXT NOT NULL DEFAULT 'consolidated',  -- consolidated=合并口径 / parent=母公司口径
  metric_id           INTEGER NOT NULL REFERENCES metric(metric_id), -- 哪个指标
  period_start_date   TEXT NOT NULL DEFAULT '',              -- 期间起点（YYYY-MM-DD）；时点指标写 '' 哨兵（NOT NULL 便于判重）
  period_end_date     TEXT NOT NULL,                        -- 数据对应的经济期间终点（YYYY-MM-DD），如 2025-12-31；见 1.5
  period_role         TEXT NOT NULL,                        -- 年报中的哪一列：current=本年 / prior=上年 / closing=期末 / opening=期初（查询便利列，不进唯一键）
  value_num           REAL NOT NULL,                        -- 值，已按 unit_scale 归一化到基础单位（元）
  updated_at          TEXT NOT NULL,                        -- 写入时间
  -- 唯一键：同一公司、同一年报、同一报告类型/市场/准则/币种、同一指标、同一合并口径、同一经济期间终点 → 只允许一行
  -- （period_role 可由 period_end_date 与 report_year 推导，故不进键；measurement_basis / period_kind 是指标属性，在 metric 表）
  UNIQUE (company_id, report_year, report_type, market, accounting_standard,
          currency, metric_id, consolidation, period_end_date)
);

-- 按公司+年报查整份报告
CREATE INDEX idx_fact_company_year ON financial_fact(company_id, report_year);
-- 按指标+日期做时间序列 / 跨公司对比
CREATE INDEX idx_fact_metric_date ON financial_fact(metric_id, period_end_date);
```

### 2.4 视图

```sql
-- 查询用扁平视图：事实 + 公司码/简称 + 指标码/中英文名/口径，日常查询直接用它
CREATE VIEW v_fact_export AS
SELECT c.company_code, c.legal_name_zh,
       m.metric_code, m.name_zh, m.name_en, m.period_kind, m.measurement_basis,
       f.report_year, f.report_type, f.market, f.accounting_standard,
       f.consolidation, f.period_start_date, f.period_end_date,
       f.period_role, f.value_num, f.currency, f.unit_scale
FROM financial_fact f
JOIN company c ON c.company_id = f.company_id
JOIN metric m ON m.metric_id = f.metric_id;

-- 同一经济期间的最新版本（跨年报重述）：按公司/指标/口径/期间/市场/准则/币种分组，取 report_year 最新的一行
-- （measurement_basis、period_kind 是指标属性，metric_id 已隐含，无需再分区）
CREATE VIEW v_fact_latest AS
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
```

> 平均：按 `report_year` 取同一指标的 `closing` 与 `opening` 两行计算 `(closing + opening)/2`，不单独存行。

## 三、当前科目编码

| 中文科目 | metric_code | period_kind | 备注 |
|---|---|---|---|
| 营收 | `revenue` | duration | |
| 营业利润 | `operating_profit` | duration | CAS 概念，IFRS 只宜标 related |
| 营业外收入 | `non_operating_income` | duration | |
| 应收账款 | `accounts_receivable` | instant | |
| 应收票据 | `notes_receivable` | instant | |
| 应收款项融资 | `receivables_financing` | instant | CAS 专有 |
| 存货 | `inventories` | instant | |
| 预付款项 | `prepayments` | instant | |
| 应付账款 | `accounts_payable` | instant | |
| 应付票据 | `notes_payable` | instant | |
| 预收款项 | `advance_receipts` | instant | |
| 合同负债 | `contract_liabilities` | instant | |
| 应付职工薪酬 | `employee_benefits_payable` | instant | |
| 应交税费 | `taxes_payable` | instant | |
| 固定资产 | `fixed_assets` | instant | |
| 在建工程 | `construction_in_progress` | instant | |
| 无形资产 | `intangible_assets` | instant | |
| 经营活动现金流净额 | `net_cash_from_operating_activities` | duration | |
| 存货_原材料 | `inventory_raw_materials` | instant | 附注，`carrying_amount` |
| 存货_在产品 | `inventory_work_in_progress` | instant | 同上 |
| 存货_库存商品 | `inventory_finished_goods` | instant | 同上 |
| 存货_自制半成品 | `inventory_semi_finished_goods` | instant | 同上 |
| 存货_周转材料 | `inventory_turnover_materials` | instant | 同上 |
| 存货_发出商品 | `inventory_goods_shipped` | instant | 同上 |
| 存货_包装物 | `inventory_packaging` | instant | 同上 |
| 存货_低值易耗品 | `inventory_low_value_consumables` | instant | 同上 |
| 存货_委托加工物资 | `inventory_consigned_processing_materials` | instant | 同上 |
| 存货_在途物资 | `inventory_goods_in_transit` | instant | 同上 |

## 四、写入语义

- 唯一键：`(company_id, report_year, report_type, market, accounting_standard, currency, metric_id, consolidation, period_end_date)`。`period_role` 不进键（可由日期推导），`measurement_basis` 已移至 `metric` 表。
- 默认：`INSERT ... ON CONFLICT DO NOTHING`，重复跑不增行、不覆盖旧值。
- `--force`：在一个事务内先删 `(company_id, report_year, report_type, market, accounting_standard, currency, consolidation)` 范围内的旧事实，再插入本次结果；清理已删除指标，避免陈旧行。
- 一个 PDF 对应一组 `report_year + market + accounting_standard + currency`；事实逐条写入。
- `period_end_date`：`current/closing` 用报告期末；`prior/opening` 用上一年同期；`period_start_date` 对 `duration` 写期间起始日，对 `instant` 写 `''`。
- `value_num`：按 `unit_scale` 归一化到基础单位后写入；`currency`/`unit_scale` 同时保留，便于审计。
- Excel 与 SQLite 独立：Excel 保存成功后写库；写库失败只记日志，不回滚 Excel；`--strict-db` 时抛错。

## 五、配置与代码改动

### 5.1 配置

`config/subject_dict.yaml`：每个科目增加 `code`、`name_en`、`period_kind`（写入 `metric` 表）；附注科目增加 `measurement_basis: carrying_amount`。`statement_type` 由 `statement` 推导，不另配置。

```yaml
营收:
  statement: 合并利润表
  row: ["其中：营业收入"]
  values: [本年]
  target: 营收
  code: revenue
  name_en: Revenue
  period_kind: duration
```

`config/target_schema.yaml`：

```yaml
paths:
  database: /path/to/financial.db   # 可空；为空则不导出

report_defaults:
  market: A
  accounting_standard: CAS
  currency: CNY
  unit_scale: 1
  fiscal_year_end: "12-31"

companies:
  泸州老窖:
    sheet: 泸州老窖
    code: CN_000568
    name_en: Luzhou Laojiao Co., Ltd.
    report: {}                     # 继承 defaults
  腾讯控股:                         # 示例
    sheet: 腾讯控股
    code: HK_00700
    name_en: Tencent Holdings Limited
    report:
      market: H
      accounting_standard: IFRS
      currency: HKD
      unit_scale: 1000
      fiscal_year_end: "12-31"
```

> seed 规则：公司中文名取配置的 key（如 `泸州老窖`），英文名取 `name_en`；`code` 写入 `company_code`。

### 5.2 代码

1. 新增 `extractor/db_schema.sql`：3 张表 + 2 个视图。
2. 新增 `extractor/db.py`：
   - `connect()`：`foreign_keys=ON`、WAL、busy_timeout。
   - `init_db()`：按 `PRAGMA user_version` 建表。
   - `seed_from_config()`：同步 company/metric（配置为准，不动事实）。
   - `write_report_facts()`：按报告范围 upsert；`force` 时先删后插。
3. `extractor/config.py`：增加 `database_path()`、`report_defaults()`、`company_db_config()`；`set_config_dir()` 清缓存。
4. `extractor/pipeline.py`：
   - 每个 PDF 计算 `report_year`、`period_end_date`、`market`、`accounting_standard`、`currency`、`unit_scale`。
   - 从报表页首读取“单位：元/千元/万元/千港元”，与配置不一致时记 warning，以配置为准。
   - 给 record 增加 DB 专用字段：`metric_code`、`period_role`、`consolidation`、`money_unit`（`period_kind` 取自科目配置，写入 `metric` 表）；Excel 仍只用 `year/metric/value`。
   - `period_role`：`本年→current`、`期初→opening`、`期末→closing`、`平均→average`（跳过写库）。
   - Excel 写完后按报告分组写库；`write=False` 时既不写 Excel 也不写库。
5. CLI：`extract_one_company.py`、`main.py` 增加 `--db PATH`、`--no-db`、`--strict-db`；`--force` 沿用。
6. README：补表结构、查询示例、A/H 注意事项、手工行不入库说明。
7. 依赖：只用标准库 `sqlite3`，`requirements.txt` 不变。

## 六、验证

1. **单元测试**（`tests/test_db.py`，stdlib `unittest`）：
   - 建库幂等；同键重复写入不增行；`force` 后旧值被替换、陈旧行被清理。
   - 同一年报内同一指标的 `closing` 与 `opening` 两行（`period_end_date` 不同）共存，不因唯一键去掉 `period_role` 而冲突；`v_fact_export` 正确带出 `metric.measurement_basis`。
   - A/H 同公司同年共存；`v_fact_latest` 返回两条序列。
   - 2024 年报 closing 与 2025 年报 opening 共存；最新视图取 2025。
   - 缺 `period_start_date` 时插入报错（NOT NULL）。
   - 千元单位归一化正确。
2. **集成验证**：
   - `python extract_one_company.py --company 泸州老窖 --years 2025 --db /tmp/antman_test.db`
   - 用上面的 SQL 查 2025 年报营业收入，抽 3 个指标与 Excel 对比。
   - 连跑两次，事实行数不变；加 `--force` 后行数不重复。
   - `python main.py --companies 泸州老窖 五粮液 --years 2025 --db /tmp/antman_test.db` 正常。
   - 跑一次 `calibrate.py`，确认 Excel 路径无回归。

## 七、本期不做

- 财报源文档表、PDF 哈希/页码/文件路径入库（只写日志）。
- Excel 回填/手工行导入。
- 港股 PDF 解析适配（schema 已支持；解析器需要新的 `subject_dict`/report profile）。
- 每股指标、股价/市值/股息表、汇率换算表。
- XBRL/Wind 字段映射表、重述差异视图、segment/维度表。
