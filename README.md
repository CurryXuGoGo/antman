# antman — 财报 PDF → Excel 财务科目提取引擎

从上市公司年报 PDF 中**程序化提取财务科目**，写入统一 Excel：
**一个 Excel 文件、一个 sheet 一家公司、行 = 指标、列 = 年份**，存量科目拆为期初/期末/平均三行。金额单位统一为**元**。

同时生成一个**按年镜像文件**（`target_xlsx_by_year`）：**一个 sheet 一年度、行 = 指标、列 = 公司**，
每次主文件写完后由主文件整体重建（主文件中手工添加的指标行也会一并带入）。

设计文档见 `/Users/curry_no_three/Desktop/白酒/财报PDF提取方案.md`；项目代码地图（模块职责、数据流转、配置、CLI）见 [docs/code-map.md](docs/code-map.md)。

## 目录结构

```
antman/
├── config/                     # 配置（YAML）
│   ├── subject_dict.yaml       # 科目字典（与行业无关）
│   ├── standard_migration.yaml # 版本迁移表（准则变更）
│   └── target_schema.yaml      # 路径 + 公司注册
├── extractor/                  # 引擎（Python 包）
│   ├── config.py               # 配置加载 + 有效科目配置解析
│   ├── pdf_to_text.py          # 6.1 PDF→纯文本（TXT 缓存）
│   ├── segment.py              # 6.2 报表分节
│   ├── reconstruct.py          # 6.3 表格重建
│   ├── match.py                # 6.4 行名匹配
│   ├── resolve.py              # 6.5 期间列解析
│   ├── aggregate.py            # 6.6 取值与计算
│   ├── validate.py             # 7   校验与标定
│   ├── writer.py               # 8   写回 Excel（主文件 + 按年镜像）
│   ├── notes_table.py          # 6.8 附注明细表重建（如 存货分类，取各项目账面价值）
│   └── pipeline.py             # 管线编排
├── extract_one_company.py      # 单公司入口
├── main.py                     # 批量入口
├── sync_by_year.py             # 仅用现有主文件重建按年镜像文件（不跑提取）
└── requirements.txt
```

## 数据目录约定

```
{source_root}/                    # 见 config/target_schema.yaml 的 paths.source_root
└── {公司名}/
    ├── PDF/  {公司}{年份}年报.PDF
    ├── TXT/  {公司}{年份}年报.txt   # 纯文本缓存（复用）
    └── JSON/ {公司}{年份}年报.json  # 结构化表格缓存（预留）
```

`source_root` 可配置；只要保持「公司名/ + PDF/TXT/JSON」目录结构，指向任意路径均可复用。

## 使用

```bash
cd /Users/curry_no_three/Projects/antman

# 安装依赖（首次）
python3 -m venv .venv
./.venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ -r requirements.txt

# 单公司
./.venv/bin/python extract_one_company.py --company 泸州老窖
./.venv/bin/python extract_one_company.py --company 泸州老窖 --years 2015 2018 2019 2020 2021

# 批量
./.venv/bin/python main.py

# 仅用现有主文件重建按年镜像文件（一 sheet 一年度，行=指标，列=公司）
./.venv/bin/python sync_by_year.py

# 指定数据集自带的配置目录（配置随数据集走；缺省=仓库内 config/，也可用环境变量 ANTMAN_CONFIG_DIR）
./.venv/bin/python main.py --config-dir /Users/curry_no_three/Desktop/科技/config
```

## SQLite 导出

Excel 之外可同时把提取值写入 SQLite（3 张表 `company` / `metric` / `financial_fact` + 2 个视图），供跨公司、跨年度查询；
设计与表结构（逐列中文注释）见 [docs/sqlite-export.md](docs/sqlite-export.md)，建表脚本为 `extractor/db_schema.sql`。

```bash
./.venv/bin/python main.py                          # 写配置 paths.database 指向的库
./.venv/bin/python main.py --db /tmp/antman.db      # 临时指定库文件
./.venv/bin/python main.py --no-db                  # 本次不写库
./.venv/bin/python main.py --force                  # 重解析 PDF，并重写该年报的旧事实
./.venv/bin/python -m unittest tests/test_db.py     # 单元测试
```

```sql
-- 泸州老窖 2025 年报的营业收入
SELECT f.value_num FROM v_fact_export f
WHERE f.company_code = 'CN_000568' AND f.report_year = 2025
  AND f.metric_code = 'revenue' AND f.period_role = 'current';
```

- 重复运行不会覆盖已有事实（与 Excel 一致）；`--force` 才重写。
- 科目需在 `subject_dict.yaml` 配置 `code`（英文名）、`period_kind`，公司需在 `target_schema.yaml` 配置 `code`，否则不入库。
- Excel 中的手工行/公式不入库；`_平均` 不落库，由期初/期末计算。

## 多数据集约定

antman 是通用工具，**每个数据集自带一份 `config/`**（放在数据根目录下），互不干扰：

```
{数据根目录}/
├── config/                 # 该数据集的 3 个 yaml（科目字典/迁移表/路径与公司注册）
├── {公司A}/ (PDF/ TXT/ JSON/)
├── {公司B}/ (PDF/ TXT/ JSON/)
└── xxx公司数据.xlsx        # target_schema.yaml 里的 target_xlsx
```

新接入一个数据集：建 `config/`（可复制现有 3 个 yaml，改 `target_schema.yaml` 的路径与公司注册即可），运行时加 `--config-dir` 指向它。

## 说明

- 提取资产负债表科目时记录 `期初/期末/平均`，利润表/现金流量表记录 `本年`；存量科目按 `values` 列出的项逐个输出（如 `[期初, 期末]` 只出两行）。
- **附注明细表**：科目的 `statement` 写成 `subject_dict.yaml` 文末 `notes_tables` 里的表名（如 `存货分类`），引擎会在「合并财务报表项目注释」中按标题定位该表，
  取 `value_column`（账面价值）列的期末/期初值，输出 `存货_原材料_期末` 这类指标行。新增其他附注表只需在 `notes_tables` 加一条定位规则并注册科目。
- 版本迁移（新金融工具准则→应收款项融资、新收入准则→合同负债）由 `standard_migration.yaml` 驱动，切换年按公司覆盖。
- 流水日志记录「时间 / 文件 / 科目 / 取值 / 成败」。