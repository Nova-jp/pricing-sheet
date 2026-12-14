"""
国債の代表年限の利回り(research.quant.jgb_tenor)のテスト。

実行方法:
    python -m unittest tests.test_research_jgb_tenor -v
    (合成データ。新発の枠(利率変更で同じ償還日の2銘柄を含む)を外すこと、残存で按分すること、枠に2銘柄あれば平均、
     はさめない・値が無いときは None、2年のように枠をさかのぼること、neon.db と同じ形の表から読めることを確かめる。
     表の組み立ては pandas が無い環境(会社PC)ではskip)
"""

import importlib.util
import sqlite3
import sys
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common.bond import settlement_date  # noqa: E402
from research.quant import jgb_tenor as jt  # noqa: E402

HAS_PANDAS = importlib.util.find_spec("pandas") is not None
TRADE = date(2026, 12, 11)  # 金曜 → 受渡 12/14
SETTLE = settlement_date(TRADE, 1)


def _line(m: date) -> float:  # 残存に比例する利回り(%)
    return 2.0 + 0.1 * (m - SETTLE).days / 365.0


def _bonds():
    # 10年: 償還日は3か月ごと。最新の枠(2036-09-20)には利率変更の新しい回号(385)と前の回号(384)
    rows = [
        (380, date(2035, 9, 20), date(2025, 10, 2)),
        (381, date(2035, 12, 20), date(2026, 1, 6)),
        (382, date(2036, 3, 20), date(2026, 4, 2)),
        (383, date(2036, 6, 20), date(2026, 7, 2)),
        (384, date(2036, 9, 20), date(2026, 10, 6)),
        (385, date(2036, 9, 20), date(2026, 12, 3)),
    ]
    return [jt.Bond(f"{s}", "10Y", s, m, f) for s, m, f in rows]


class TenorYieldTest(unittest.TestCase):
    def setUp(self):
        self.bonds = _bonds()
        self.yields = {b.code: _line(b.maturity) for b in self.bonds}
        self.yields["384"] = self.yields["385"] = 9.99  # 新発の枠は使われないはず

    def test_excludes_newest_maturity_slot(self):
        self.assertEqual(jt.prior_slots(self.bonds, TRADE)[:2], [date(2036, 6, 20), date(2036, 3, 20)])

    def test_new_series_appears_on_first_auction(self):
        # 384 の初回入札の前日は、383 の枠が新発
        slots = jt.prior_slots(self.bonds, date(2026, 10, 5))
        self.assertEqual(slots[0], date(2036, 3, 20))

    def test_interpolates_between_bracketing_slots(self):
        r = jt.tenor_yield(TRADE, self.bonds, self.yields, 9.25)
        self.assertAlmostEqual(r.value, 2.0 + 0.1 * 9.25, places=12)  # 直線の上なら按分で戻る
        self.assertEqual((r.short, r.long), (date(2035, 12, 20), date(2036, 3, 20)))
        t_s, t_l = [(m - SETTLE).days / 365.0 for m in (r.short, r.long)]
        self.assertAlmostEqual(r.weight_long, (9.25 - t_s) / (t_l - t_s), places=12)

    def test_slot_with_two_bonds_is_averaged(self):
        bonds = self.bonds + [jt.Bond("x", "10Y", 379, date(2036, 3, 20), date(2025, 7, 1))]
        ys = dict(self.yields, x=self.yields["382"] + 0.02)
        base = jt.tenor_yield(TRADE, self.bonds, self.yields, 9.25)
        r = jt.tenor_yield(TRADE, bonds, ys, 9.25)
        self.assertAlmostEqual(r.value - base.value, 0.01 * r.weight_long, places=12)

    def test_no_extrapolation(self):
        self.assertIsNone(jt.tenor_yield(TRADE, self.bonds, self.yields, 9.9))  # 1個前より長い
        self.assertIsNone(jt.tenor_yield(TRADE, self.bonds, self.yields, 8.0, max_slots=3))  # さかのぼりが足りない

    def test_missing_quote_gives_none(self):
        ys = dict(self.yields)
        del ys["381"]
        self.assertIsNone(jt.tenor_yield(TRADE, self.bonds, ys, 9.25))

    def test_two_year_walks_back(self):
        # 2年: 毎月新しい償還日。1.75年は4個前まで要る日がある
        bonds = [jt.Bond(f"{i}", "2Y", i, date(2028, i, 1), date(2026, i - 1, 28)) for i in range(2, 13)]
        ys = {b.code: _line(b.maturity) for b in bonds}
        r = jt.tenor_yield(TRADE, bonds, ys, 1.75)
        self.assertAlmostEqual(r.value, 2.0 + 0.1 * 1.75, places=12)
        self.assertIsNone(jt.tenor_yield(TRADE, bonds, ys, 1.75, max_slots=2))


@unittest.skipUnless(HAS_PANDAS, "pandas が無い環境ではskip")
class PanelTest(unittest.TestCase):
    def test_reads_neon_db_tables(self):
        con = sqlite3.connect(":memory:")
        con.executescript("""
            CREATE TABLE bonds (bond_code TEXT, kind TEXT, series INTEGER, coupon REAL, issue_date TEXT, maturity_date TEXT);
            CREATE TABLE auction (bond_code TEXT, auction_date TEXT);
            CREATE TABLE closes (trade_date TEXT, bond_code TEXT, compound_yield REAL);
        """)
        for b in _bonds():
            con.execute("INSERT INTO bonds VALUES (?,?,?,?,?,?)", (b.code, b.kind, b.series, 1.0, None, b.maturity.isoformat()))
            con.execute("INSERT INTO auction VALUES (?,?)", (b.code, b.first_auction.isoformat()))
            con.execute("INSERT INTO closes VALUES (?,?,?)", (TRADE.isoformat(), b.code, _line(b.maturity)))
        wide = jt.panel(con, tenors={"10Y": 9.25})
        self.assertEqual(list(wide.columns), ["10Y"])
        self.assertAlmostEqual(float(wide.iloc[0, 0]), 2.0 + 0.1 * 9.25, places=12)
        detail = jt.panel(con, tenors={"10Y": 9.25}, detail=True)
        self.assertEqual(detail.iloc[0]["long"], date(2036, 3, 20))


if __name__ == "__main__":
    unittest.main()
