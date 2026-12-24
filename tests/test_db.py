"""SQLite 导出单元测试（stdlib unittest）。

运行（在 antman 目录下）：
    ./.venv/bin/python -m unittest tests/test_db.py
"""
import os
import sqlite3
import tempfile
import unittest

from extractor import db
from extractor.pipeline import period_role_of

COMPANIES = {
    "测试公司": {"code": "CN_000001", "name_en": "Test Co., Ltd."},
}
SUBJECTS = {
    "营收": {"statement": "合并利润表", "target": "营收", "code": "revenue",
           "name_en": "Revenue", "period_kind": "duration"},
    "应收账款": {"statement": "合并资产负债表", "target": "应收账款", "code": "accounts_receivable",
              "name_en": "Accounts receivable", "period_kind": "instant"},
    "存货_原材料": {"statement": "存货分类", "target": "存货_原材料", "code": "inventory_raw_materials",
                "name_en": "Raw materials", "period_kind": "instant",
                "measurement_basis": "carrying_amount"},
    "无码科目": {"statement": "合并利润表", "target": "无码科目", "values": ["本年"]},
}
CTX_A = {"market": "A", "accounting_standard": "CAS", "currency": "CNY",
         "unit_scale": 1, "fiscal_year_end": "12-31"}


def rec(code, role, value, year=2025):
    return {"year": year, "metric": code, "value": value, "metric_code": code,
            "period_role": role, "consolidation": "consolidated"}


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "nested", "test.db")
        self.conn = db.connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def fresh(self):
        db.init_db(self.conn)
        db.seed_from_config(self.conn, COMPANIES, SUBJECTS)

    def q(self, sql, *params):
        return self.conn.execute(sql, params).fetchall()

    # ---------- 建库 / seed ----------
    def test_init_db_idempotent(self):
        db.init_db(self.conn)
        db.init_db(self.conn)       # 第二次应跳过建表，不报错
        self.assertEqual(self.q("PRAGMA user_version")[0][0], 1)
        tables = {r[0] for r in self.q("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        self.assertTrue({"company", "metric", "financial_fact", "v_fact_export", "v_fact_latest"} <= tables)

    def test_seed_keeps_ids_and_updates_names(self):
        self.fresh()
        before = dict(self.q("SELECT metric_code, metric_id FROM metric"))
        subjects = dict(SUBJECTS, 营收=dict(SUBJECTS["营收"], name_en="Revenue (updated)"))
        db.seed_from_config(self.conn, COMPANIES, subjects)
        after = dict(self.q("SELECT metric_code, metric_id FROM metric"))
        self.assertEqual(before, after)     # 码不变，主键稳定
        self.assertEqual(self.q("SELECT name_en FROM metric WHERE metric_code='revenue'")[0][0],
                         "Revenue (updated)")
        # 无 code 的科目不入库；statement_type 由来源推导；附注科目带口径
        self.assertEqual(self.q("SELECT COUNT(*) FROM metric")[0][0], 3)
        self.assertEqual(self.q("SELECT statement_type FROM metric WHERE metric_code='revenue'")[0][0],
                         "income_statement")
        self.assertEqual(self.q("SELECT measurement_basis FROM metric WHERE metric_code='inventory_raw_materials'")[0][0],
                         "carrying_amount")
        self.assertEqual(self.q("SELECT statement_type FROM metric WHERE metric_code='inventory_raw_materials'")[0][0],
                         "notes")

    # ---------- 写入语义 ----------
    def test_write_idempotent_and_force(self):
        self.fresh()
        company = {"code": "CN_000001"}
        ctx = dict(CTX_A, report_year=2025)
        rows = [rec("revenue", "current", 100.0), rec("accounts_receivable", "closing", 50.0),
                rec("accounts_receivable", "opening", 40.0)]
        r1 = db.write_report_facts(self.conn, company, ctx, rows)
        self.assertEqual((r1["inserted"], r1["skipped"]), (3, 0))
        r2 = db.write_report_facts(self.conn, company, ctx, rows)
        self.assertEqual((r2["inserted"], r2["skipped"]), (0, 3))     # 默认不覆盖
        self.assertEqual(self.q("SELECT COUNT(*) FROM financial_fact")[0][0], 3)

        # force：新值替换旧值，本次未包含的旧事实（陈旧行）被清理
        r3 = db.write_report_facts(self.conn, company, ctx, [rec("revenue", "current", 120.0)], force=True)
        self.assertEqual((r3["inserted"], r3["deleted"]), (1, 3))
        self.assertEqual(self.q("SELECT value_num FROM financial_fact")[0][0], 120.0)

    def test_average_and_missing_code_skipped(self):
        self.fresh()
        r = db.write_report_facts(self.conn, {"code": "CN_000001"}, dict(CTX_A, report_year=2025),
                                  [rec("revenue", "average", 1.0), rec(None, "current", 2.0)])
        self.assertEqual((r["inserted"], r["skipped_role"], r["skipped_code"]), (0, 1, 1))

    def test_closing_and_opening_coexist_within_report(self):
        self.fresh()
        db.write_report_facts(self.conn, {"code": "CN_000001"}, dict(CTX_A, report_year=2025),
                              [rec("accounts_receivable", "closing", 50.0),
                               rec("accounts_receivable", "opening", 40.0)])
        rows = self.q("SELECT period_role, period_start_date, period_end_date, value_num "
                      "FROM financial_fact ORDER BY period_end_date")
        self.assertEqual(rows, [("opening", "", "2024-12-31", 40.0), ("closing", "", "2025-12-31", 50.0)])

    def test_latest_view_prefers_newest_report(self):
        self.fresh()
        company = {"code": "CN_000001"}
        db.write_report_facts(self.conn, company, dict(CTX_A, report_year=2024),
                              [rec("accounts_receivable", "closing", 100.0)])
        db.write_report_facts(self.conn, company, dict(CTX_A, report_year=2025),
                              [rec("accounts_receivable", "opening", 101.0)])   # 重述后的上年数
        self.assertEqual(self.q("SELECT COUNT(*) FROM financial_fact")[0][0], 2)
        latest = self.q("SELECT report_year, value_num FROM v_fact_latest WHERE period_end_date='2024-12-31'")
        self.assertEqual(latest, [(2025, 101.0)])

    def test_a_and_h_coexist(self):
        self.fresh()
        company = {"code": "CN_000001"}
        ctx_h = dict(CTX_A, report_year=2025, market="H", accounting_standard="IFRS",
                     currency="HKD", unit_scale=1000)
        db.write_report_facts(self.conn, company, dict(CTX_A, report_year=2025),
                              [rec("revenue", "current", 100.0)])
        db.write_report_facts(self.conn, company, ctx_h, [rec("revenue", "current", 105.5)])
        rows = self.q("SELECT currency, unit_scale, value_num FROM v_fact_latest ORDER BY currency")
        self.assertEqual(rows, [("CNY", 1, 100.0), ("HKD", 1000, 105500.0)])   # 千元归一化到元

    def test_export_view_carries_metric_attributes(self):
        self.fresh()
        db.write_report_facts(self.conn, {"code": "CN_000001"}, dict(CTX_A, report_year=2025),
                              [rec("inventory_raw_materials", "closing", 7.0)])
        row = self.q("SELECT company_code, metric_code, name_en, period_kind, measurement_basis, period_role "
                     "FROM v_fact_export")
        self.assertEqual(row, [("CN_000001", "inventory_raw_materials", "Raw materials",
                                "instant", "carrying_amount", "closing")])

    def test_write_without_seed_fails_softly(self):
        db.init_db(self.conn)
        r = db.write_report_facts(self.conn, {"code": "CN_999999"}, dict(CTX_A, report_year=2025),
                                  [rec("revenue", "current", 1.0)])
        self.assertEqual(r["inserted"], 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM financial_fact")[0][0], 0)

    # ---------- 日期推导 ----------
    def test_period_dates(self):
        self.assertEqual(db.period_dates(2025, "current", "duration", "12-31"), ("2025-01-01", "2025-12-31"))
        self.assertEqual(db.period_dates(2025, "prior", "duration", "12-31"), ("2024-01-01", "2024-12-31"))
        self.assertEqual(db.period_dates(2025, "closing", "instant", "12-31"), ("", "2025-12-31"))
        self.assertEqual(db.period_dates(2025, "opening", "instant", "12-31"), ("", "2024-12-31"))
        # 港股 3-31 年结
        self.assertEqual(db.period_dates(2025, "current", "duration", "03-31"), ("2024-04-01", "2025-03-31"))
        self.assertEqual(db.period_dates(2025, "opening", "instant", "03-31"), ("", "2024-03-31"))
        with self.assertRaises(ValueError):
            db.period_dates(2025, "current", "instant", "13-01")

    def test_period_role_of(self):
        subj = {"target": "应收账款"}
        self.assertEqual(period_role_of(subj, "应收账款"), "current")
        self.assertEqual(period_role_of(subj, "应收账款_期初"), "opening")
        self.assertEqual(period_role_of(subj, "应收账款_期末"), "closing")
        self.assertEqual(period_role_of(subj, "应收账款_平均"), "average")


if __name__ == "__main__":
    unittest.main()
