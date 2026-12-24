"""批量入口：遍历 target_schema 里的所有公司。

用法（在 antman 目录下）：
    ./.venv/bin/python main.py
    ./.venv/bin/python main.py --companies 泸州老窖 五粮液
    ./.venv/bin/python main.py --years 2015 2018
    ./.venv/bin/python main.py --no-db              # 本次不导出 SQLite
"""
import argparse

from extractor import config as cfg, pipeline
from extractor.log import get_logger

log = get_logger("antman")


def main():
    ap = argparse.ArgumentParser(description="批量提取公司年报财务科目并写入 Excel / SQLite")
    ap.add_argument("--companies", nargs="*", help="公司名列表（缺省=target_schema 全部）")
    ap.add_argument("--years", nargs="*", type=int, help="指定年份（缺省=全部年报）")
    ap.add_argument("--force", action="store_true", help="强制重新解析 PDF（忽略 TXT 缓存），并重写 Excel 已有值与 SQLite 该年报旧事实")
    ap.add_argument("--config-dir", help="配置目录（缺省=仓库内 config/，可随数据集放置）")
    ap.add_argument("--db", help="SQLite 文件路径（覆盖配置 paths.database）")
    ap.add_argument("--no-db", action="store_true", help="本次不导出 SQLite")
    ap.add_argument("--strict-db", action="store_true", help="写 SQLite 失败时抛错（缺省只记日志）")
    args = ap.parse_args()

    if args.config_dir:
        cfg.set_config_dir(args.config_dir)

    db_path = pipeline.resolve_db_path(args.db, args.no_db)
    companies = args.companies or list(cfg.target().get("companies", {}).keys())
    for c in companies:
        log.info("=" * 60)
        log.info("开始处理公司：%s", c)
        records = pipeline.extract_company(c, years=args.years, force=args.force,
                                           db_path=db_path, strict_db=args.strict_db)
        log.info("公司 %s 提取 %d 条记录", c, len(records))
    log.info("全部完成。")


if __name__ == "__main__":
    main()