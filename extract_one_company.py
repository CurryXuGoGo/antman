"""单公司入口。

用法（在 antman 目录下）：
    ./.venv/bin/python extract_one_company.py --company 泸州老窖
    ./.venv/bin/python extract_one_company.py --company 泸州老窖 --years 2015 2018 2019 2020 2021
    ./.venv/bin/python extract_one_company.py --company 泸州老窖 --force
"""
import argparse

from extractor import config as cfg, pipeline
from extractor.log import get_logger

log = get_logger("antman")


def main():
    ap = argparse.ArgumentParser(description="提取某公司年报财务科目并写入目标 Excel")
    ap.add_argument("--company", required=True, help="公司名（对应 source_root 下的目录名）")
    ap.add_argument("--years", nargs="*", type=int, help="指定年份（缺省=全部年报）")
    ap.add_argument("--force", action="store_true", help="强制重新解析 PDF（忽略 TXT 缓存）")
    ap.add_argument("--config-dir", help="配置目录（缺省=仓库内 config/，可随数据集放置）")
    args = ap.parse_args()

    if args.config_dir:
        cfg.set_config_dir(args.config_dir)

    records = pipeline.extract_company(args.company, years=args.years, force=args.force)
    log.info("完成：%s 共提取 %d 条记录", args.company, len(records))


if __name__ == "__main__":
    main()