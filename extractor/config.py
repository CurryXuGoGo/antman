"""配置加载与「有效科目配置」解析（科目字典 + 版本迁移 + 公司覆盖）。"""
import os
from functools import lru_cache

import yaml

from .log import get_logger

log = get_logger("extractor.config")

# 配置目录：优先环境变量 ANTMAN_CONFIG_DIR（每个数据集可自带 config/），缺省为仓库内 config/
_DEFAULT_CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")
_CONFIG_DIR = os.environ.get("ANTMAN_CONFIG_DIR") or _DEFAULT_CONFIG_DIR


def _load(name):
    path = os.path.join(_CONFIG_DIR, name)
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=None)
def subjects():
    return _load("subject_dict.yaml").get("subjects", {})


@lru_cache(maxsize=None)
def notes_tables():
    """附注明细表定位规则（subject_dict.yaml 的 notes_tables 段）：{表名: {title_pattern, header_keywords, value_column}}。"""
    return _load("subject_dict.yaml").get("notes_tables", {})


@lru_cache(maxsize=None)
def migration():
    return _load("standard_migration.yaml")


@lru_cache(maxsize=None)
def target():
    return _load("target_schema.yaml")


def load_all():
    return {"subjects": subjects(), "migration": migration(), "target": target()}


def company_sheet_names():
    """按 target_schema 的 companies 顺序返回各公司 sheet 名（未配置 sheet 则用公司名）。"""
    return [c.get("sheet", name) for name, c in target().get("companies", {}).items()]


def database_path():
    """SQLite 文件路径（paths.database）；未配置或为空字符串表示不导出。"""
    return (target().get("paths", {}).get("database") or "").strip() or None


_REPORT_DEFAULTS = {"market": "A", "accounting_standard": "CAS", "currency": "CNY",
                    "unit_scale": 1, "fiscal_year_end": "12-31"}


def report_defaults():
    """报告默认上下文（市场/准则/币种/单位/年结日），缺省项用内置默认补齐。"""
    return dict(_REPORT_DEFAULTS, **(target().get("report_defaults") or {}))


def company_db_config(company):
    """某公司的数据库配置：{code, name_en, name_zh, report}，report 为合并了 report_defaults 的报告上下文。"""
    c = target().get("companies", {}).get(company, {}) or {}
    report = dict(report_defaults(), **(c.get("report") or {}))
    report["unit_scale"] = int(report["unit_scale"])
    return {"code": c.get("code"), "name_en": c.get("name_en"), "name_zh": company, "report": report}


def statement_kind_and_name(subject):
    """subject['statement'] 形如 '合并利润表' -> (kind='合并', name='利润表')"""
    stmt = subject.get("statement", "")
    if stmt.startswith("合并"):
        return "合并", stmt[len("合并"):]
    if stmt.startswith("母公司"):
        return "母公司", stmt[len("母公司"):]
    return None, stmt


def resolve_effective(subject_name, subject, company, year):
    """返回某 (公司, 年份) 下该科目的有效配置（含 present 判定）。"""
    mig = migration().get("subjects", {})
    overrides = migration().get("company_overrides", {})
    eff = dict(subject)
    eff["subject_name"] = subject_name
    eff["present"] = True
    if subject_name in mig:
        rule = mig[subject_name]
        # 行名映射（某些年份财报格式合并/更名）
        alias = rule.get("row_alias", {})
        if year in alias:
            alias_row = alias[year]
            if alias_row is None:
                eff["present"] = False
                log.info("解析 %s(%s@%d): 该年与其他科目合并列示，不单独取数", subject_name, company, year)
            else:
                eff["row"] = [alias_row]
                log.info("解析 %s(%s@%d): 行名映射为 %s", subject_name, company, year, alias_row)
        # 新准则切换年（present 判定）
        switch = overrides.get(company, {}).get(subject_name, rule.get("default_switch_year"))
        if switch is not None and year < switch:
            eff["present"] = False
            log.info("解析 %s(%s@%d): present=false（%d 年尚无此行）", subject_name, company, year, switch)
    return eff


def set_config_dir(path):
    """指定配置目录（配置随数据集走：每个数据集可自带 config/），并清空已加载配置的缓存。"""
    global _CONFIG_DIR
    _CONFIG_DIR = path
    subjects.cache_clear()
    notes_tables.cache_clear()
    migration.cache_clear()
    target.cache_clear()
    log.info("使用配置目录：%s", path)