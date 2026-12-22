"""
今日約定したオプション(engine/position/option_trades.py)のテスト。

- 先物オプション: 限月の表記(JBH7・2703)、プレミアム → ボラ → 同じプレミアム、bp vol の往復、今の先物でのグリークス、
  金利1bpへの換算(FutOptシートと同じ式)
- 現物オプション: プレミアム → ボラの往復、スライドで今の単利が動きデルタが変わる、ロングのコールはデルタがマイナス
- スワップション: プレミアム → volの往復、Payerの買いはデルタがプラス・ATMのストラドルはほぼ0、デルタが今のカーブの
  フォワードの差分と一致、ピラーに分けた合計 = 合計のデルタ、UDFの行とグリッド

実行方法:
    python -m unittest tests.test_position_option_trades -v
"""

import math
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common import bond, udf_common  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.common.option import term  # noqa: E402
from engine.common.option.bond import pricer  # noqa: E402
from engine.position import bonds, udf  # noqa: E402
from engine.position import option_trades as ot  # noqa: E402
from tests.test_market_risk import _rt_range  # noqa: E402
from tests.test_position import FRIDAY, PILLARS, _curves  # noqa: E402

MODE = term.CONTINUOUS_MODE


class FutOptionTest(unittest.TestCase):
    CONTRACTS = {"2026-12": ot.FutContract(0.7, -0.08, 130.5)}

    def test_option_month(self):
        self.assertEqual(ot.parse_option_month("JBZ6", FRIDAY), (2026, 12))
        self.assertEqual(ot.parse_option_month("jbf7", FRIDAY), (2027, 1))
        self.assertEqual(ot.parse_option_month("2611", FRIDAY), (2026, 11))
        self.assertEqual(ot.parse_option_month("2026-11", FRIDAY), (2026, 11))
        with self.assertRaises(ValueError):
            ot.parse_option_month("JBA6", FRIDAY)

    def test_premium_round_trip_and_greeks(self):
        expiry = date(2026, 11, 30)  # 12月限の取引最終日(前月の最終営業日)
        t = term.option_term(FRIDAY, expiry, MODE)
        premium = pricer.black_premium(pricer.CALL, 130.0, 130.5, 4.0, t)
        row = ot.fut_option_row("JBZ6", "C", 130.5, 10, premium * 100, None, 130.0, self.CONTRACTS, FRIDAY, MODE)
        h = {k: row[i] for i, k in enumerate(ot.FUT_OPT_HEADER)}
        self.assertEqual(h["Underlying"], "2026-12")
        self.assertEqual(h["Expiry"], expiry)
        self.assertAlmostEqual(h["Price vol (%)"], 4.0, places=6)
        # グリークスは今の先物(130.5)で
        g = pricer.black_greeks(pricer.CALL, 130.5, 130.5, 4.0, t)
        self.assertAlmostEqual(h["Delta (lots)"], 10 * g.delta, places=6)
        self.assertAlmostEqual(h["Delta (mn/bp)"], 10 * g.delta * -0.08 / 0.7, places=6)  # FutOpt Y = 枚数×Δ×dP/CF
        self.assertLess(h["Delta (mn/bp)"], 0)  # コールの買い: 金利が上がると損
        self.assertAlmostEqual(h["Gamma (mn/bp2)"], 10 * g.gamma * 0.08 ** 2 / 0.7 ** 2, places=8)
        self.assertGreater(h["Gamma (mn/bp2)"], 0)
        # bp vol を入れると同じ価格ボラに戻る(約定時の先物で換算)
        row2 = ot.fut_option_row("JBZ6", "C", 130.5, 10, None, h["bp vol"], 130.0, self.CONTRACTS, FRIDAY, MODE)
        self.assertAlmostEqual(row2[3], 4.0, places=8)

    def test_errors(self):
        rows = ot.fut_option_rows([
            ("JBZ6", "C", 130.5, 1, 50, None, None),  # Premiumには約定時の先物が要る
            ("JBZ6", "C", 130.5, 1, 50, 5, 130.0),  # 両方
            ("JBH7", "P", 130, 1, None, 5, None),  # 3月限は表に無い
            (None,),
        ], self.CONTRACTS, FRIDAY, MODE)
        self.assertIn("Fut at trade", rows[0][-1])
        self.assertIn("どちらか一方", rows[1][-1])
        self.assertIn("2027-03", rows[2][-1])
        self.assertEqual(rows[3], [""] * len(ot.FUT_OPT_HEADER))


class BondOptionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        self.store.save_jgb_bonds([JgbRecord("JB999", "JP09990067=", "XX", 1.7, date(2035, 9, 20))])
        self.store.save_jgb_closes([JgbClose(FRIDAY, "JB999", 1.700)])

    def tearDown(self):
        self.tmp.cleanup()

    def _ctx(self, slide_now=0.0):
        return ot.BondContext(self.store, FRIDAY, FRIDAY, 0.5, MODE, lambda y: slide_now, lambda m: "9Y")

    def test_round_trip_and_slide(self):
        expiry, settle = date(2026, 10, 23), date(2026, 10, 26)
        with self.store:
            base = ot.bond_option_row("JB999", "Call", 100.0, expiry, settle, 1000, None, 0.4, 2.0, self._ctx())
            h = {k: base[i] for i, k in enumerate(ot.BOND_OPT_HEADER)}
            self.assertEqual(h["Message"], "")
            self.assertAlmostEqual(h["Trade yield"], 1.72)
            self.assertAlmostEqual(h["bp vol"], 0.4, places=10)
            # 同じボラのプレミアムを入れると同じボラに戻る
            t = h["T"]
            premium = pricer.black_premium(pricer.CALL, h["Fwd clean"], 100.0, h["Price vol (%)"], t)
            again = ot.bond_option_row("JB999", "C", 100.0, expiry, settle, 1000, premium * 100, None, 2.0, self._ctx())
            self.assertAlmostEqual(again[7], h["Price vol (%)"], places=6)
            self.assertLess(h["Delta (mn/bp)"], 0)  # コールの買い
            self.assertGreater(h["Gamma (mn/bp2)"], 0)
            # 今のスライドが上がる(価格が下がる)とコールのデルタ(の絶対値)は小さくなる
            moved = ot.bond_option_row("JB999", "C", 100.0, expiry, settle, 1000, None, 0.4, 2.0, self._ctx(10.0))
            self.assertAlmostEqual(moved[3], 1.80)
            self.assertLess(abs(moved[9]), abs(h["Delta (mn/bp)"]))
            # デルタの換算は BondOptシートと同じ: Δ × 額面 × dP / 100(dPは基準日の引け)
            dp = bonds.bond_risk(self.store, bonds.BondPosition("JB999", 100.0), FRIDAY).dp
            spot = bond.settlement_date(FRIDAY, 1)
            jgb = bond.Jgb(1.7, date(2035, 9, 20))
            fwd = bond.forward_price(jgb, bond.price_from_simple_yield(jgb, 1.70, spot), spot, settle, 0.5)
            g = pricer.black_greeks(pricer.CALL, fwd.clean, 100.0, h["Price vol (%)"], t)
            self.assertAlmostEqual(h["Delta (mn/bp)"], g.delta * 1000 * dp / 100, places=8)

    def test_interpolate(self):
        f = ot.interpolate([1, 2, 5, "x"], [1.0, 3.0, "", 9.0])
        self.assertEqual(f(0.5), 1.0)
        self.assertAlmostEqual(f(1.5), 2.0)
        self.assertEqual(f(10), 3.0)


class SwaptionTest(unittest.TestCase):
    def setUp(self):
        self.curves = _curves()

    def _one(self, *row):
        return ot.swaption_greeks(self.curves, [row], FRIDAY, MODE)[0]

    def test_premium_round_trip_and_delta(self):
        g = self._one("1Y", "10Y", "Payer", None, 1000, None, 80.0, None)
        self.assertIsInstance(g, Exception)  # Strikeが空欄
        atm = self._one("1Y", "10Y", "Payer", 2.0, 1000, None, 80.0, None)
        k = atm.forward
        g = self._one("1Y", "10Y", "Payer", k + 0.1, 1000, None, 80.0, None)
        self.assertAlmostEqual(g.vol, 80.0)
        self.assertGreater(g.delta, 0)
        self.assertGreater(g.gamma, 0)
        self.assertGreater(g.vega, 0)
        self.assertLess(g.theta, 0)
        # 同じvolのフォワード・プレミアムを入れると同じvolに戻る
        res = ot.price(self.curves.base, ot.trades.trade_params(
            self.curves, ot.trades.Trade(g.start, "10Y", 1.0, "REC")))
        df = self.curves.base.curve.discount(ot.ql.Date.from_date(g.start))
        stdev = 80.0 / 1e4 * math.sqrt(g.days / 252)
        prem = ot.bachelier(ot.PAYER, k / 100, (k + 0.1) / 100, stdev) * res.annuity / df * 1e4
        again = self._one("1Y", "10Y", "P", k + 0.1, 1000, prem, None, k)
        self.assertAlmostEqual(again.vol, 80.0, places=6)
        # デルタ = 想定元本 × 年金 × ∂V/∂F(1bp)。差分で確かめる(年金は動かさない)
        a = res.annuity
        up = ot.bachelier(ot.PAYER, k / 100 + 1e-6, (k + 0.1) / 100, stdev)
        dn = ot.bachelier(ot.PAYER, k / 100 - 1e-6, (k + 0.1) / 100, stdev)
        self.assertAlmostEqual(g.delta, 1000 * a * (up - dn) / 2e-6 * 1e-4, places=6)
        # ATMのストラドルのデルタはほぼ0、レシーバーの買いはマイナス
        self.assertAlmostEqual(self._one("1Y", "10Y", "Straddle", k, 1000, None, 80.0, None).delta, 0.0, places=6)
        self.assertLess(self._one("1Y", "10Y", "Receiver", k, 1000, None, 80.0, None).delta, 0)
        # ピラーに分けた合計 = 合計
        parts = ot.split(g)
        self.assertAlmostEqual(sum(v[0] for v in parts.values()), g.delta, places=8)
        self.assertAlmostEqual(sum(v[1] for v in parts.values()), g.gamma, places=10)

    def test_udf(self):
        args = (["1Y", "2Y", None, "1Y"], ["10Y", "5Y", None, "10Y"], ["Payer", "Receiver", None, "Payer"],
                [2.0, 2.0, None, 2.0], [1000, -500, None, 100], [None, None, None, 30], [80, 70, None, 60],
                [None, None, None, None])
        with mock.patch.object(udf_common, "_db_fixings", lambda: {}), \
                mock.patch.object(udf_common, "_today", lambda: FRIDAY):
            udf._option_trade_cache.clear()
            rows = udf.PosSwaptionTradeRisk(*args, _rt_range(), "Continuous", FRIDAY)
            grid = udf.PosSwaptionTradeGrid(*args, _rt_range(), "Continuous", FRIDAY, PILLARS)
        self.assertEqual(rows[0], ot.SWAPTION_HEADER)
        self.assertEqual(len(rows), 5)
        msg = ot.SWAPTION_HEADER.index("Message")
        delta = ot.SWAPTION_HEADER.index("Delta (mn/bp)")
        self.assertEqual(rows[1][msg], "")
        self.assertGreater(rows[2][delta], 0)  # レシーバーの売り
        self.assertEqual(rows[3], [""] * len(ot.SWAPTION_HEADER))
        self.assertIn("どちらか一方", rows[4][msg])
        self.assertEqual(grid[0], ["Delta", "Gamma"])
        self.assertEqual(len(grid), len(PILLARS) + 1)
        self.assertAlmostEqual(sum(r[0] for r in grid[1:]), rows[1][delta] + rows[2][delta], places=6)


if __name__ == "__main__":
    unittest.main()
