"""PositionSheetの下段のマーケットの枠(ASW・Fwd。engine/position/market_view.py)のテスト。"""

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from engine.common import asw, bond, udf_common  # noqa: E402
from engine.common.curve import bootstrap_curve  # noqa: E402
from engine.common.historical_store import AswRate, HistoricalStore  # noqa: E402
from engine.common.market_data import Market  # noqa: E402
from engine.common.swap_pricer import par_rate  # noqa: E402
from engine.fwd import history as fwd_history  # noqa: E402
from engine.fwd import udf as fwd_udf  # noqa: E402
from engine.position import market_view  # noqa: E402
from engine.position import udf  # noqa: E402
from tests.test_curve_repricing import SPOT_RATES  # noqa: E402

BASE = date(2026, 9, 30)
TODAY = date(2026, 10, 1)


def _market(as_of_date):
    boot = bootstrap_curve(as_of_date, SPOT_RATES)
    return Market(as_of_date, boot.curve, boot.index, {})


class BondCodeTest(unittest.TestCase):
    def test_bond_code(self):
        self.assertEqual(market_view.bond_code("JB380"), "003800067")
        self.assertEqual(market_view.bond_code(" jn491 "), "004910042")
        self.assertEqual(market_view.bond_code("JU19"), "000190054")
        for bad in ("XX12", "JB", "JB12a"):
            with self.assertRaises(ValueError):
                market_view.bond_code(bad)


class AswTest(unittest.TestCase):
    def test_same_definition_as_batch(self):
        # 朝バッチ(asw_quotes)と同じ部品: 複利 − MMS
        market = _market(TODAY)
        jgb = bond.Jgb(1.7, date(2036, 9, 20))
        row = market_view.asw_row(market, jgb.coupon, jgb.maturity, 1.85, "SA")
        spot = asw.spot_bond(jgb, 1.85, TODAY)
        mms = asw.mms_rate(market, jgb.maturity, asw.MMS_CONVENTIONS["SA"])
        self.assertEqual(row[0], spot.compound_yield)
        self.assertAlmostEqual(row[1], mms, places=12)
        self.assertAlmostEqual(row[2], (spot.compound_yield - mms) * 100, places=10)

    def test_udf_rows(self):
        market = _market(TODAY)
        with mock.patch.object(udf_common, "_market", return_value=SimpleNamespace(base=market)), \
                mock.patch.object(udf_common, "_today", return_value=TODAY):
            rows = udf.PosAswRates(["JB385", None, "JL198"], [date(2036, 9, 20), None, None],
                                   [2.8, None, 3.8], [2.675, None, 3.55], [["1", "1Y", 1.0]], "pa", TODAY)
        self.assertEqual(rows[0], list(market_view.ASW_HEADER))
        expected = market_view.asw_row(market, 2.8, date(2036, 9, 20), 2.675, "PA")
        self.assertEqual(rows[1][:3], expected)
        self.assertEqual(rows[2], ["", "", "", ""])  # 銘柄コードが空欄の行は空欄
        self.assertEqual(rows[3][:3], ["", "", ""])  # 償還日が無い行は理由を出して他の行は続ける
        self.assertIn("JL198", rows[3][3])

    def test_bad_convention(self):
        with self.assertRaisesRegex(ValueError, "PA/SA"):
            udf.PosAswRates(["JB385"], [date(2036, 9, 20)], [2.8], [2.6], [], "QA", TODAY)

    def test_close_from_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = HistoricalStore(Path(tmp) / "h.db")
            store.save_asw_day(BASE, {"003850067": AswRate(0.12, 0.13)}, "hash")
            with mock.patch.object(udf_common, "_historical_store", return_value=store):
                self.assertEqual(udf.PosCloseAsw(["JB385", "", "JL198"], "SA", BASE), [[13.0], [""], [""]])
                self.assertEqual(udf.PosCloseAsw(["JB385"], "PA", BASE), [[12.0]])


class ForwardTest(unittest.TestCase):
    def test_same_contract_as_fwd_monitor(self):
        # 今の値は分析ブックの FwdLive と同じ取引・同じ値
        market = _market(TODAY)
        labels = ["1y1y", None, "10Y1Y"]
        with mock.patch.object(udf_common, "_market", return_value=SimpleNamespace(base=market)), \
                mock.patch.object(udf_common, "_today", return_value=TODAY):
            mine = udf.PosForwardRates(labels, [["1", "1Y", 1.0]], TODAY, TODAY)
            theirs = fwd_udf.FwdLive(labels, [["1", "1Y", 1.0]], TODAY)
        self.assertEqual(mine, theirs)

    def test_close_uses_today_contract(self):
        # 引けは今日の取引を基準日のカーブで評価する(基準日の取引ではない)
        close = _market(BASE)
        with mock.patch.object(udf_common, "_market", return_value=SimpleNamespace(base=close)), \
                mock.patch.object(udf_common, "_today", return_value=TODAY):
            rows = udf.PosForwardRates(["5y5y"], [], BASE, TODAY)
        terms = fwd_history.live_terms(["5y5y"], TODAY)[0]
        self.assertAlmostEqual(rows[0][0], par_rate(close, terms).target_fixrate, places=12)

    def test_no_labels(self):
        with self.assertRaises(ValueError):
            udf.PosForwardRates([None, ""], [], TODAY, TODAY)


class SharedPcaUdfTest(unittest.TestCase):
    def test_reexported(self):
        import PositionSheet
        import SwapAnalysis
        for name in ("PcaModel", "PcaResidStd", "PcaActual", "PcaActualInfo", "PcaWindow"):
            self.assertIs(getattr(PositionSheet, name), getattr(SwapAnalysis, name))


if __name__ == "__main__":
    unittest.main()
