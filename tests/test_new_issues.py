"""
新発債の銘柄情報(data/new_issues.toml、engine/common/new_issues.py)のテスト。

- ファイルの読み込みと書き間違いのエラー(知らない項目・日付でない値・重複・銘柄コードの形)
- DBとの合成: DBが正、DBに無ければファイル、食い違いは note、発行日はファイルのものをDBの銘柄にも使う
- 引け値: DBとファイルの評価日以前で直近の新しいほう(同じ日ならDB)
- スポットの受渡日 = max(T+1, 発行日)
- 使う側: JgbMaster(BondOptionのBondsシート)・ASWPricer・PositionSheetの現物が新発債を計算できること

実行方法:
    python -m unittest tests.test_new_issues -v
"""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.bond_option import udf as bo_udf  # noqa: E402
from engine.common import bond, new_issues  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.position import bonds  # noqa: E402
from engine.common import asw  # noqa: E402
from engine.swap_pricing.asw import close  # noqa: E402
from tests.test_asw_pricer import _HEADER, FRIDAY, _AswDbCase, _row  # noqa: E402

NEW_TOML = """
[[bond]]
code = "jb500"
coupon = 1.9
maturity = 2036-12-20
issue_date = 2026-10-05

[[bond]]
code = "JB999"
coupon = 1.7
maturity = 2035-09-20
issue_date = 2026-10-01

[[close]]
code = "JB500"
date = 2026-09-24
yield = 1.80

[[close]]
code = "jb500"
date = 2026-09-25
yield = 1.85
"""


class _FileCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "new_issues.toml"
        self.patch = mock.patch.object(new_issues, "NEW_ISSUES_PATH", self.path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")


class LoadTest(_FileCase):
    def test_missing_file_is_empty(self):
        self.assertEqual(new_issues.load(), new_issues.NewIssues({}, {}))

    def test_reads_bonds_and_closes(self):
        self.write(NEW_TOML)
        issues = new_issues.load()
        self.assertEqual(issues.bonds["JB500"], new_issues.NewIssue("JB500", 1.9, date(2036, 12, 20), date(2026, 10, 5)))
        self.assertEqual(set(issues.bonds), {"JB500", "JB999"})
        self.assertEqual(issues.closes, {"JB500": {date(2026, 9, 24): 1.80, date(2026, 9, 25): 1.85}})

    def test_issue_date_is_optional(self):
        self.write('[[bond]]\ncode = "JN500"\ncoupon = 1\nmaturity = 2028-12-01\n')
        self.assertIsNone(new_issues.load().bonds["JN500"].issue_date)
        self.assertEqual(new_issues.load().bonds["JN500"].coupon, 1.0)

    def test_mistakes_are_errors(self):
        cases = {
            "unknown key": '[[bond]]\ncode = "JB500"\ncoupon = 1.9\nmaturity = 2036-12-20\nisue_date = 2026-10-05\n',
            "not a date": '[[bond]]\ncode = "JB500"\ncoupon = 1.9\nmaturity = "2036-12-20"\n',
            "missing coupon": '[[bond]]\ncode = "JB500"\nmaturity = 2036-12-20\n',
            "text coupon": '[[bond]]\ncode = "JB500"\ncoupon = "1.9"\nmaturity = 2036-12-20\n',
            "bad code": '[[bond]]\ncode = "JZ500"\ncoupon = 1.9\nmaturity = 2036-12-20\n',
            "duplicate": '[[bond]]\ncode = "JB500"\ncoupon = 1.9\nmaturity = 2036-12-20\n' * 2,
            "issue after maturity": '[[bond]]\ncode = "JB500"\ncoupon = 1.9\nmaturity = 2036-12-20\nissue_date = 2037-01-01\n',
            "unknown table": '[bonds]\ncode = "JB500"\n',
            "close without date": '[[close]]\ncode = "JB500"\nyield = 1.8\n',
            "close text yield": '[[close]]\ncode = "JB500"\ndate = 2026-09-25\nyield = "1.8"\n',
            "close unknown key": '[[close]]\ncode = "JB500"\ndate = 2026-09-25\nyield = 1.8\nsource = "x"\n',
            "close duplicate": '[[close]]\ncode = "JB500"\ndate = 2026-09-25\nyield = 1.8\n' * 2,
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.write(text)
                with self.assertRaises(ValueError):
                    new_issues.load()


class LookupTest(_FileCase):
    def setUp(self):
        super().setUp()
        self.store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        self.store.save_jgb_bonds([JgbRecord("JB999", "JP09990067=", "XX", 1.7, date(2035, 9, 20))])

    def test_file_only_bond(self):
        self.write(NEW_TOML)
        ref = new_issues.lookup(self.store, " jb500 ")
        self.assertEqual(ref, new_issues.BondRef("JB500", 1.9, date(2036, 12, 20), date(2026, 10, 5), False, ""))

    def test_db_wins_and_issue_date_comes_from_file(self):
        self.write(NEW_TOML)
        ref = new_issues.lookup(self.store, "JB999")
        self.assertEqual((ref.coupon, ref.maturity, ref.issue_date, ref.in_db, ref.note),
                         (1.7, date(2035, 9, 20), date(2026, 10, 1), True, ""))

    def test_mismatch_is_noted(self):
        self.write('[[bond]]\ncode = "JB999"\ncoupon = 1.6\nmaturity = 2035-09-20\n')
        ref = new_issues.lookup(self.store, "JB999")
        self.assertEqual(ref.coupon, 1.7)
        self.assertIn("DBの値を使います", ref.note)

    def test_unknown_bond(self):
        self.assertIsNone(new_issues.lookup(self.store, "JB500"))
        self.assertEqual(new_issues.lookup(self.store, "JB999").issue_date, None)

    def test_close_takes_newer_of_db_and_file(self):
        self.write(NEW_TOML + '\n[[close]]\ncode = "JB999"\ndate = 2026-09-24\nyield = 1.60\n'
                   '\n[[close]]\ncode = "JB999"\ndate = 2026-09-22\nyield = 1.55\n')
        self.store.save_jgb_closes([JgbClose(date(2026, 9, 24), "JB999", 1.65), JgbClose(date(2026, 9, 18), "JB500", 1.70)])
        issues = new_issues.load()
        close = lambda code, d: tuple(new_issues.close(self.store, code, d, issues))  # noqa: E731
        self.assertEqual(close("JB500", FRIDAY), (FRIDAY, 1.85))  # ファイルが新しい
        self.assertEqual(close("JB500", date(2026, 9, 24)), (date(2026, 9, 24), 1.80))  # 評価日以前で直近
        self.assertEqual(close("JB500", date(2026, 9, 20)), (date(2026, 9, 18), 1.70))  # DBが新しい
        self.assertEqual(close("JB999", FRIDAY), (date(2026, 9, 24), 1.65))  # 同じ日はDB
        self.assertEqual(close("JB999", date(2026, 9, 23)), (date(2026, 9, 22), 1.55))
        self.assertIsNone(new_issues.close(self.store, "JB500", date(2026, 9, 1), issues))

    def test_spot_settlement(self):
        self.assertEqual(new_issues.spot_settlement(FRIDAY, None), date(2026, 9, 28))
        self.assertEqual(new_issues.spot_settlement(FRIDAY, date(2026, 10, 5)), date(2026, 10, 5))
        self.assertEqual(new_issues.spot_settlement(FRIDAY, date(2026, 9, 1)), date(2026, 9, 28))


class JgbMasterTest(unittest.TestCase):
    def test_adds_new_issues_and_issue_dates(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = HistoricalStore(Path(tmp.name) / "historical.db")
        store.save_jgb_bonds([
            JgbRecord("JB999", "JP09990067=", "XX", 1.7, date(2035, 9, 20)),
            JgbRecord("JX999", "JP09990068=", "YY", 2.3, date(2054, 12, 20)),
        ])
        store.save_jgb_closes([JgbClose(FRIDAY, "JB999", 1.7), JgbClose(date(2026, 9, 24), "JX999", 2.4)])
        issues = new_issues.NewIssues(
            {
                "JB500": new_issues.NewIssue("JB500", 1.9, date(2036, 12, 20), date(2026, 10, 5)),
                "JB999": new_issues.NewIssue("JB999", 1.7, date(2035, 9, 20), date(2026, 10, 1)),
                "JN400": new_issues.NewIssue("JN400", 0.5, date(2026, 9, 1), None),  # 償還済みは出さない
            },
            {
                "JB500": {date(2026, 9, 25): 1.85, date(2026, 9, 28): 9.99},  # 評価日より後は使わない
                "JB999": {date(2026, 9, 24): 1.6},  # DBのほうが新しい
                "JX999": {FRIDAY: 2.45},  # ファイルのほうが新しい
            },
        )
        with store:
            rows = bo_udf.jgb_master_rows(store.jgb_master(FRIDAY), issues, FRIDAY)
        self.assertEqual([r[0] for r in rows], ["JB999", "JB500", "JX999"])
        self.assertEqual(rows[0][3:5] + rows[0][7:], [1.7, FRIDAY, date(2026, 10, 1)])
        self.assertEqual(rows[1], ["JB500", 1.9, date(2036, 12, 20), 1.85, FRIDAY, "", "", date(2026, 10, 5)])
        self.assertEqual(rows[2][3:5] + rows[2][7:], [2.45, FRIDAY, ""])


class AswNewIssueTest(_AswDbCase):
    def setUp(self):
        super().setUp()
        self.file = Path(self.tmp.name) / "new_issues.toml"
        self.file.write_text(NEW_TOML, encoding="utf-8")
        self.patch = mock.patch.object(new_issues, "NEW_ISSUES_PATH", self.file)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        super().tearDown()

    def test_new_issue_settles_on_issue_date(self):
        (r,) = self._price(_row(bond_code="JB500", override=1.85))
        self.assertEqual(r["message"], "")
        self.assertEqual((r["coupon"], r["maturity"], r["close"]), (1.9, date(2036, 12, 20), 1.85))
        self.assertEqual(r["settle"], date(2026, 10, 5))
        jgb = bond.Jgb(1.9, date(2036, 12, 20))
        self.assertEqual(r["price"], bond.price_from_simple_yield(jgb, 1.85, date(2026, 10, 5)))
        self.assertNotEqual(r["par-par asw"], "")

    def test_new_issue_uses_file_close_and_slide(self):
        (r,) = self._price(_row(bond_code="JB500", slide=1.0))
        self.assertEqual(r["message"], "")
        self.assertEqual((r["close"], r["close date"]), (1.85, FRIDAY))
        self.assertAlmostEqual(r["simple yield"], 1.86, places=12)

    def test_without_any_close_asks_for_override(self):
        self.file.write_text('[[bond]]\ncode = "JB500"\ncoupon = 1.9\nmaturity = 2036-12-20\n', encoding="utf-8")
        (r,) = self._price(_row(bond_code="JB500"))
        self.assertIn("yield override", r["message"])

    def test_close_table_uses_issue_date(self):
        with self.store:
            out = close.price_table([_HEADER, _row(bond_code="JB500")], FRIDAY, self.store)
        r = dict(zip(close.OUTPUT_HEADER, out[1]))
        self.assertIn("カーブ", r["close message"])  # このテストのDBに引け日のカーブは無い(複利は先に出る)
        jgb = bond.Jgb(1.9, date(2036, 12, 20))
        self.assertEqual(r["close compound yield"], asw.spot_bond(jgb, 1.85, FRIDAY, date(2026, 10, 5)).compound_yield)
        self.assertNotEqual(asw.spot_bond(jgb, 1.85, FRIDAY).settle, date(2026, 10, 5))

    def test_db_bond_uses_issue_date_from_file(self):
        (r,) = self._price(_row())
        self.assertEqual(r["settle"], date(2026, 10, 1))


class PositionNewIssueTest(_FileCase):
    def test_bond_risk_of_new_issue(self):
        self.write(NEW_TOML)
        store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        with store:
            (risk, from_file, missing) = bonds.bond_risks(
                store, [bonds.BondPosition("JB500", 100.0, 1.83), bonds.BondPosition("JB500", 100.0)], FRIDAY,
            ) + bonds.bond_risks(store, [bonds.BondPosition("JB500", 100.0)], date(2026, 9, 23))
        self.assertEqual((risk.coupon, risk.maturity, risk.simple_yield), (1.9, date(2036, 12, 20), 1.83))
        jgb = bond.Jgb(1.9, date(2036, 12, 20))
        self.assertEqual(risk.clean, bond.price_from_simple_yield(jgb, 1.83, date(2026, 10, 5)))
        self.assertLess(risk.delta, 0)
        self.assertEqual((from_file.simple_yield, from_file.close_date), (1.85, FRIDAY))  # ファイルの引け値
        self.assertIsInstance(missing, ValueError)  # 評価日以前の引け値が無いので利回りが要る

    def test_broken_file_errors_every_row(self):
        self.write("[[bond]]\ncode = 1\n")
        store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        with store:
            out = bonds.bond_risks(store, [bonds.BondPosition("JB500", 1.0), None], FRIDAY)
        self.assertIsInstance(out[0], ValueError)
        self.assertIsNone(out[1])


if __name__ == "__main__":
    unittest.main()
