# antman 代码地图

> 面向人检视的项目说明：每个文件做什么、数据怎么流转、配置怎么写、怎么运行。
> 标注「本次新增」的部分属于 SQLite 导出功能，按《sqlite-export.md》实现。
> 最后更新：2026-12-23

---

## 1. 项目一句话

antman 把上市公司年报 PDF 中的财务科目**程序化**提取出来，写入 Excel（一 sheet 一公司 + 一 sheet 一年度的镜像文件），并可导出到 SQLite 供跨公司/跨年度查询。引擎不含行业知识，**提取什么、从哪张表、哪一行、取哪列**全部由 YAML 配置决定。

---

## 2. 目录结构

```
antman/
├── config/                         # 配置（数据驱动，换数据集只改这里）
│   ├── subject_dict.yaml           # 科目字典：提取哪些科目、来源、取值口径、目标行名、DB 字段
│   ├── standard_migration.yaml     # 版本迁移表：会计准则变更导致的行名迁移 / 切换年
│   └── target_schema.yaml          # 路径、公司注册、报告默认上下文
├── extractor/                      # 引擎（Python 包）
│   ├── log.py                      # 统一日志
│   ├── config.py                   # 配置加载与「有效科目配置」解析
│   ├── pdf_to_text.py              # 6.1 PDF → 纯文本（TXT 缓存）
│   ├── segment.py                  # 6.2 报表分节（标题锚定）
│   ├── reconstruct.py              # 6.3 主报表表格重建（坐标聚类）
│   ├── notes_table.py              # 6.8 附注明细表重建（如 存货分类）
│   ├── match.py                    # 6.4 行名匹配（归一化 + 脚注剔除 + 前缀兜底）
│   ├── resolve.py                  # 6.5 期间列语义（预留，管线未直接调用）
│   ├── aggregate.py                # 6.6 取值与计算（本年 / 期初期末平均）
│   ├── validate.py                 # 7   校验与标定（calibrate.py 使用）
│   ├── writer.py                   # 8   写回 Excel（主文件 + 按年镜像）
│   ├── db_schema.sql               # 本次新增：SQLite 建表脚本（3 表 + 2 视图，逐列中文注释）
│   ├── db.py                       # 本次新增：SQLite 连接 / 建库 / seed / 写事实
│   └── pipeline.py                 # 管线编排：单公司全流程
├── extract_one_company.py          # CLI：单公司
├── main.py                         # CLI：批量
├── sync_by_year.py                 # CLI：仅用主文件重建按年镜像
├── calibrate.py                    # CLI：与《财务指标.xlsx》对账标定
├── tests/test_db.py                # 本次新增：SQLite 导出单元测试（stdlib unittest）
├── docs/
│   ├── sqlite-export.md            # SQLite 导出技术方案
│   └── code-map.md                 # 本文
├── requirements.txt                # pdfplumber / PyYAML / openpyxl（SQLite 用标准库）
└── README.md
```

---

## 3. 数据流转

```
{source_root}/{公司}/PDF/{公司}{年份}年报.pdf
        │  pdf_to_text.pdf_to_text()           ——命中 TXT 缓存则跳过解析
        ▼
{公司}/TXT/{原名}.txt  ──►  pages: list[str]（每页一段文本）
        │  segment.detect_statements(pages)     ——识别 合并/母公司 各报表所在页
        ▼
   ┌─────────────────────────────┬──────────────────────────────────┐
   │ 主报表（合并资产负债表等）     │ 附注明细表（如 存货分类）             │
   │ reconstruct.parse_statement() │ notes_table.find_table_start()     │
   │  按坐标聚行、数字归列           │ notes_table.parse_notes_table()    │
   │  → rows=[label,[左,右]]        │  按标题定位、处理折行/粘连/竖排      │
   │  缓存 JSON/{原名}_{报表}.json  │  → rows=[label,[期末,期初]]          │
   └──────────────┬──────────────┴──────────────────────────────────┘
                  ▼
   cfg.resolve_effective()  ——合并科目字典 + 版本迁移表，得到该年有效行名与 present 标志
   match.find_row()         ——归一化后精确/前缀匹配，必须唯一命中
   aggregate.aggregate()    ——按 values 口径取值：[本年]→1 个值；[期初,期末(,平均)]→逐项
                  ▼
   records: [{year, metric, value, metric_code, period_role, consolidation}]
                  │
        ┌─────────┴──────────┐
        ▼                    ▼
  writer.write_company()    db.write_report_facts()  （本次新增）
  主 Excel：一 sheet 一公司   SQLite：financial_fact 长表
        │
        ▼
  writer.write_by_year()
  按年镜像：一 sheet 一年度，行=指标，列=公司（每次由主文件整体重建）
```

缓存层级（都落在数据集目录 `{source_root}/{公司}/` 下，`--force` 时全部重算）：

| 缓存 | 路径 | 作用 |
|---|---|---|
| TXT | `TXT/{原名}.txt` | PDF 全文，按 `=====PAGE:n=====` 分页；用于分节、附注表定位 |
| JSON | `JSON/{原名}_{报表名}.json` | 重建后的表格行；主报表与附注表共用同一套缓存逻辑 |

---

## 4. 模块职责与关键函数

### 4.1 `extractor/config.py` — 配置加载
| 函数 | 作用 |
|---|---|
| `subjects()` / `migration()` / `target()` / `notes_tables()` | 读取三个 YAML（`lru_cache`） |
| `statement_kind_and_name(subj)` | `'合并利润表'` → `('合并', '利润表')` |
| `resolve_effective(name, subj, company, year)` | 合并版本迁移表：该年行名别名、`present` 标志（旧准则尚无此行 → 留空不报错） |
| `company_sheet_names()` | 按 `companies` 注册顺序取 sheet 名（按年镜像列顺序） |
| `set_config_dir(path)` | 切换配置目录并清空缓存（`--config-dir` / 环境变量 `ANTMAN_CONFIG_DIR`） |
| `database_path()` / `report_defaults()` / `company_db_config()` | 本次新增：数据库路径、报告默认上下文（市场/准则/币种/单位/年结日）、公司级覆盖 |

### 4.2 `extractor/pdf_to_text.py`
- `pdf_to_text(pdf_path, txt_path, force)`：返回 `pages`；缓存存在且非空直接读回。

### 4.3 `extractor/segment.py` — 报表分节
- `TITLE_RE`：行首即标题，可带编号前缀，如 `三、合并利润表`。
- `detect_statements(pages)` → `[{kind, name, start, end}]`，只记每张报表首次出现（忽略附注重复）。
- `find_statement(statements, "合并", "利润表")`。

### 4.4 `extractor/reconstruct.py` — 主报表表格重建
- `_group_by_line(words)`：同页 `top` 相差 ≤3pt 聚成一行（**不跨页**）。
- `_column_centers(words)`：数字 `x0` 单链聚类，取成员最多的两簇 = 左(期末/本年)、右(期初/上年)。
- `parse_statement(pdf_path, json_path, statement, force)` → `{"header": None, "rows": [[label, [左, 右]], …]}`，JSON 缓存。

### 4.5 `extractor/notes_table.py` — 附注明细表重建
- `find_table_start(pages, table_cfg)`：按 `title_pattern` 找标题；标题后 40 行内须出现全部 `header_keywords`（排除会计政策正文里的同名段落）。
- `parse_notes_table(...)` → 与主报表同构的 `rows=[label, [期末, 期初]]`。
- 内部处理：表头跨页、单元格内数字折行、相邻数字粘连、标签折行/逐字竖排、孤立数字行、金额末尾脚注号；取值列按「数字 x 范围与表头词范围重叠」归属，左=期末、右=期初。

### 4.6 `extractor/match.py` — 行名匹配
- `match_key(s)`：归一化（只留中文/字母/数字）并剔除前/后脚注引用。
- `find_row(rows, candidates)`：精确 → 正向前缀 → 反向前缀（截断标签），要求唯一命中；0 或多命中返回 `None`（管线记 warning，不取数）。

### 4.7 `extractor/aggregate.py` — 取值口径
- `aggregate(subj, values_list)`：`values=[本年]` → `{target: 左列}`；`values` 含 `期初/期末/平均` → 按列出的项逐个输出 `{target_期初, target_期末, target_平均}`。列序：左=期末/本年，右=期初/上年。

### 4.8 `extractor/writer.py` — Excel
- `write_company(target_xlsx, sheet_name, metric_order, records, force)`：年列表头**只增不改**（新年份追加末尾），已有值非 `--force` 不覆盖，手加行（如 ROCE）保留。
- `write_by_year(company_wb, by_year_xlsx, company_sheets, cached_wb)`：由主工作簿整体重建按年镜像；公式格取缓存值（转置后公式引用会错位，故不复制公式）。

### 4.9 `extractor/db.py` — SQLite（本次新增）
| 函数 | 作用 |
|---|---|
| `connect(path)` | 打开/新建库：`foreign_keys=ON`、WAL、`busy_timeout`；父目录不存在则创建 |
| `init_db(conn)` | 执行 `db_schema.sql`，`PRAGMA user_version=1`，重复执行幂等 |
| `statement_type_of(statement_name)` | 来源报表名 → `metric.statement_type`（附注表一律 `notes`） |
| `seed_from_config(conn, companies, subjects)` | 按 `company_code` / `metric_code` upsert 公司与指标（码不变，名称以配置为准）；无 `code` 者跳过并 warning |
| `period_dates(report_year, period_role, period_kind, fiscal_year_end)` | 推导 `period_start_date` / `period_end_date`：时点指标起始日写 `''`；期间指标为「上年结日+1 天 ~ 本年结日」；`prior/opening` 用上一年 |
| `write_report_facts(conn, company_cfg, report_ctx, records, force)` | 写一份年报的事实：`value_num = value × unit_scale`；默认 `ON CONFLICT DO NOTHING`；`force` 时同事务内先删报告范围再插入。返回 `{inserted, skipped, deleted, skipped_role, skipped_code}` |

### 4.10 `extractor/pipeline.py` — 管线
- `parse_year(filename)`：从文件名取 `(20\d{2})`。
- `period_role_of(subj, metric)`：由 `aggregate` 输出的指标名推导 `period_role`（`target` 本身 → `current`，后缀 `期初/期末/平均` → `opening/closing/average`）。
- `detect_unit_scale(pages, statements)`：读合并报表页首「单位：元/千元/…」对应的倍数，用于与配置核对（不一致只告警，以配置为准）。
- `resolve_db_path(cli_db, no_db)`：合成实际库路径：`--no-db` > `--db` > 配置 `paths.database`；`None` 表示不导出。
- `expand_metric_order(subjects)`：按字典顺序展开 Excel 行名（流量 1 行；存量按 `values` 逐项）。
- `extract_company(company, years, force, write, db_path, strict_db)`：遍历该公司 PDF → 逐科目取数 → 写 Excel → 写按年镜像 → 写 SQLite。`write=False` 时既不写 Excel 也不写库。
- `write_database(db_path, company, company_cfg, records, force, strict_db)`：建库 → 同步字典 → 按年报分组写事实；失败记 error，`strict_db` 时抛出。

### 4.11 其他
- `validate.py`：`validate_record()` 类型校验、`compare()` 与期望值对账（供 `calibrate.py`）。
- `resolve.py`：`columns_for(statement_name)` 期间列语义表，目前管线用 `aggregate` 内的固定列序，此模块为预留。
- `log.py`：`get_logger(name)`，格式 `时间 | 级别 | 消息`，中文、`%` 懒参数；每个逻辑出口（跳过 / 命中缓存 / 写入 / 失败）都有日志。

---

## 5. 配置说明

### 5.1 `config/target_schema.yaml`
```yaml
paths:
  source_root: /…/白酒数据          # 源根目录：其下按「公司名/」组织，公司内固定 PDF/、TXT/、JSON/
  target_xlsx: /…/白酒公司数据.xlsx   # 主 Excel（一 sheet 一公司）
  target_xlsx_by_year: /…_按年.xlsx  # 按年镜像（一 sheet 一年度）
  database: /…/financial_report.db   # 本次新增：SQLite 文件；为空则不导出
  report_dir: /…/report

report_defaults:                    # 本次新增：报告默认上下文
  market: A                          # A / H
  accounting_standard: CAS           # CAS / IFRS / HKFRS
  currency: CNY                      # ISO 4217
  unit_scale: 1                      # 报表原始单位：元=1、千元=1000、万元=10000、百万元=1000000
  fiscal_year_end: "12-31"           # 年结日，港股可为 "03-31"

companies:                          # 公司注册：公司名（= 目录名）→ sheet 名、内部码、英文名、报告覆盖
  泸州老窖:
    sheet: 泸州老窖
    code: CN_000568                 # 本次新增：内部稳定码，唯一、永不复用
    name_en: Luzhou Laojiao Co., Ltd.
    # report: {market: H, accounting_standard: IFRS, currency: HKD, unit_scale: 1000}  # 需要时覆盖 defaults
```

### 5.2 `config/subject_dict.yaml`
```yaml
subjects:
  营收:                              # 科目名（字典内唯一，也是版本迁移表的键）
    statement: 合并利润表              # 来源：合并利润表 / 合并资产负债表 / 合并现金流量表，或附注表名
    row: ["其中：营业收入"]            # 标准行名候选（归一化后前缀匹配）
    values: [本年]                    # [本年] 1 个值；[期初, 期末, 平均] 3 个值；[期初, 期末] 2 个值
    target: 营收                      # Excel 行名（存量科目自动加 _期初/_期末/_平均 后缀）
    code: revenue                     # 本次新增：指标英文名（snake_case，永久稳定，不带口径/单位）
    name_en: Revenue                  # 本次新增
    period_kind: duration             # 本次新增：instant（时点）/ duration（期间）
  存货_原材料:
    statement: 存货分类                # 附注表 → 见下方 notes_tables
    row: [原材料]
    values: [期初, 期末]
    target: 存货_原材料
    code: inventory_raw_materials
    name_en: Inventories – raw materials
    period_kind: instant
    measurement_basis: carrying_amount   # 本次新增：reported（主报表原值，默认）/ carrying_amount（附注账面价值）

notes_tables:                        # 附注明细表定位规则
  存货分类:
    title_pattern: '^[（(]?\d+[)）.、]*\s*存货分类\s*$'
    header_keywords: [账面余额, 账面价值]
    value_column: 账面价值              # 左=期末，右=期初
```

### 5.3 `config/standard_migration.yaml`
- `subjects.{科目}.row_alias: {年份: 行名或 null}`：该年行名不同 / 并入他行（`null` = 不单独取数）。
- `subjects.{科目}.default_switch_year`：该年起才有此行。
- `company_overrides.{公司}.{科目}: 年份`：公司级切换年覆盖。

---

## 6. CLI 入口

| 命令 | 作用 | 参数 |
|---|---|---|
| `./.venv/bin/python extract_one_company.py --company 泸州老窖 [--years 2024 2025]` | 单公司提取 | `--force` 重解析 PDF；`--config-dir`；本次新增 `--db PATH`、`--no-db`、`--strict-db` |
| `./.venv/bin/python main.py [--companies A B] [--years …]` | 批量（缺省全部注册公司） | 同上 |
| `./.venv/bin/python sync_by_year.py` | 仅用现有主 Excel 重建按年镜像 | `--config-dir` |
| `./.venv/bin/python calibrate.py --company … [--years …]` | 与《财务指标.xlsx》对账 | — |
| `./.venv/bin/python -m unittest tests/test_db.py` | 本次新增：SQLite 单元测试 | — |

`--db` 覆盖配置里的 `paths.database`；`--no-db` 本次不写库；`--strict-db` 写库失败时抛错（默认只记 error 日志，不影响 Excel）。

---

## 7. SQLite 导出（本次新增，详见 `docs/sqlite-export.md`）

- 三张表：`company`（公司）、`metric`（指标：码、中英文名、来源报表、时点/期间、计量口径）、`financial_fact`（事实长表）。
- 两个视图：`v_fact_export`（关联公司/指标名的扁平视图）、`v_fact_latest`（同一经济期间的最新披露值，跨年报重述）。
- 关键字段：`report_year` = 哪一年的年报；`period_role` = 年报中的哪一列（current/prior/closing/opening，查询便利列）；`period_end_date` = 数据对应的经济期间终点（参与唯一键）。
- 唯一键：`(company_id, report_year, report_type, market, accounting_standard, currency, metric_id, consolidation, period_end_date)`。
- 写入语义：默认 `DO NOTHING`（与 Excel 非空不覆盖一致）；`--force` 先删报告范围再整批重写；`平均` 不落库，由期初/期末计算；Excel 手工行/公式不入库。

---

## 8. 已知版式处理台账（索引）

主报表与附注表在不同公司/年份的排版差异及处理规则，见《财报PDF提取方案.md》§6.7（主报表 9 条）与 §6.8（附注表 7 条）。新增公司遇到未覆盖版式时，按相同思路补到对应模块的通用逻辑里，**不按公司硬编码**。

已知的源数据异常（程序如实处理并告警，不猜测）：五粮液 2022–2025「包装物」行列错位（留空）；泸州老窖 2022–2025 金额右上角脚注号被文本层粘成第三位小数（已剔除）。
