"""Step 4 标定：把某年份 PDF 提取结果与《财务指标.xlsx》逐项对账。

用法（在 antman 目录下）：
    ./.venv/bin/python calibrate.py --company 泸州老窖 --years 2021 2022
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import openpyxl

from extractor import config as cfg, match, pipeline
from extractor.log import get_logger

log = get_logger("calibrate")

FMT = "/Users/curry_no_three/Desktop/白酒/{year}/财务指标/泸州老窖{year}年财务指标.xlsx"


def num(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).replace(",", "").strip()
    return float(t) if t else None


def load_financial(year, company="泸州老窖"):
    path = FMT.format(year=year).replace("泸州老窖", company)
    if not os.path.exists(path):
        log.warning("财务指标文件不存在：%s", path)
        return None
    wb = openpyxl.load_workbook(path, data_only=True)
    out = {}
    for sheet in ("合并资产负债表", "合并利润表", "合并现金流量表"):
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]
        items = {}
        for row in ws.iter_rows(min_row=2):
            name = row[0].value
            if name is None:
                continue
            items[str(name)] = (num(row[1].value), num(row[2].value))
        out[sheet] = items
    return out


def find_item(items, label):
    n = match.normalize_label(label)
    hits = [k for k in items if match.normalize_label(k).startswith(n)]
    if len(hits) == 1:
        return items[hits[0]]
    return None


def build_expected(fin, year):
    subjects = cfg.subjects()
    exp = {}
    for name, subj in subjects.items():
        items = fin.get(subj["statement"])
        if not items:
            continue
        pair = find_item(items, subj["row"][0])
        if pair is None:
            continue
        cur, prior = pair
        if subj["values"][0] == "本年":
            exp[(subj["target"], year)] = cur
        else:
            exp[(subj["target"] + "_期初", year)] = prior
            exp[(subj["target"] + "_期末", year)] = cur
            if cur is not None and prior is not None:
                exp[(subj["target"] + "_平均", year)] = (cur + prior) / 2
    return exp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default="泸州老窖")
    ap.add_argument("--years", nargs="*", type=int, required=True)
    ap.add_argument("--config-dir", help="配置目录（缺省=仓库内 config/，可随数据集放置）")
    args = ap.parse_args()

    if args.config_dir:
        cfg.set_config_dir(args.config_dir)

    all_ok = True
    for year in args.years:
        fin = load_financial(year, args.company)
        if fin is None:
            continue
        expected = build_expected(fin, year)
        records = pipeline.extract_company(args.company, years=[year], write=False)
        got = {(r["metric"], r["year"]): r["value"] for r in records}

        diffs = []
        missing = []
        for key, exp in expected.items():
            if key not in got:
                if exp is not None:
                    missing.append(key)   # 非空期望却缺失 -> 真缺失
                continue                  # 期望为空 -> 留空正常，不算缺失
            g = got[key]
            if (g is None and exp is None) or (g is not None and exp is not None and abs(g - exp) <= 0.01):
                continue
            diffs.append((key, g, exp))

        log.info("==== %s 标定：比对 %d 项，差异 %d，缺失 %d ====", year, len(expected), len(diffs), len(missing))
        for key, g, e in diffs:
            log.warning("  差异 %s: 提取=%s 期望=%s", key, g, e)
            all_ok = False
        for key in missing:
            log.warning("  缺失 %s（期望=%s）", key, expected[key])
            all_ok = False
    log.info("标定结论：%s", "全部通过" if all_ok else "存在差异，见上方")


if __name__ == "__main__":
    main()