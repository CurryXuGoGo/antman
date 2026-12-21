"""按年镜像入口：不跑提取，仅用现有主文件（target_xlsx）重建按年文件（target_xlsx_by_year）。

用法（在 antman 目录下）：
    ./.venv/bin/python sync_by_year.py
    ./.venv/bin/python sync_by_year.py --config-dir /path/to/config
"""
import argparse
import os
import sys

import openpyxl

from extractor import config as cfg
from extractor.log import get_logger
from extractor.writer import write_by_year

log = get_logger("sync_by_year")


def main():
    ap = argparse.ArgumentParser(description="用主文件重建按年镜像 Excel（一 sheet 一年度，行=指标，列=公司）")
    ap.add_argument("--config-dir", help="配置目录（缺省=仓库内 config/，可随数据集放置）")
    args = ap.parse_args()

    if args.config_dir:
        cfg.set_config_dir(args.config_dir)

    paths = cfg.target().get("paths", {})
    target_xlsx = paths.get("target_xlsx")
    by_year_xlsx = paths.get("target_xlsx_by_year")
    if not by_year_xlsx:
        log.error("未配置 paths.target_xlsx_by_year，无法生成按年文件")
        sys.exit(1)
    if not target_xlsx or not os.path.exists(target_xlsx):
        log.error("主文件不存在：%s", target_xlsx)
        sys.exit(1)

    log.info("读取主文件：%s", target_xlsx)
    write_by_year(
        openpyxl.load_workbook(target_xlsx), by_year_xlsx, cfg.company_sheet_names(),
        cached_wb=openpyxl.load_workbook(target_xlsx, data_only=True),   # 公式格取缓存值
    )


if __name__ == "__main__":
    main()
