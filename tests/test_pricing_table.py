"""
pricing表を1回で計算するUDF(PricingTable、engine/swap_pricing/pricing/table.py)のリグレッションテスト。

- 各行の結果が、1行用のUDFの組み立て(QuantLibの評価: price・パラレルデルタ・アニュイティ)と一致すること
- tenorかendが入っている行だけ計算し、notional・deltaが空欄の行はその列だけ空欄にすること
- 1行の入力の誤りは、その行の列を空欄にしてmessage列に理由を出すこと(表全体をエラーにしない)
- 1行あたりの評価が3回(par・PV・パラレル)で済むこと(upfrontを出す行も増えない)
- リクーポンのupfrontが、QuantLibでcoupon・traded rateそれぞれの固定金利で組んだPVの差(符号を反転し、
  スポット日のDFで割ったもの)と一致すること

実行方法:
    python -m unittest tests.test_pricing_table -v
"""

import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import QuantLib as ql  # noqa: E402

from engine.common import market, risk, udf_common  # noqa: E402
from engine.common.conventions import forward_start_date  # noqa: E402
from engine.common.risk import annuity_delta, parallel_delta, price, resolve_params, solve_notional_for_target_delta  # noqa: E402
from engine.common.terms import SwapParams, SwapTerms  # noqa: E402
from engine.swap_pricing import udf  # noqa: E402
from engine.swap_pricing.pricing import measures, table  # noqa: E402
from tests.test_market_risk import NOTIONAL, _rt_range  # noqa: E402
from tests.test_past_start import CONV  # noqa: E402

# シートから渡す入力の列(出力の列を含めない。HSTACK(B:E, G:O, S, W:X))
_HEADER = ["risk_flag", "remarks", "notional", "delta", "start", "tenor", "end", "fix rate",
           "fix freq", "fix dcf", "index", "float freq", "roll conv", "traded rate", "coupon", "pay/rec"]
MESSAGE = table.OUTPUT_HEADER.index("message")
UPFRONT = table.OUTPUT_HEADER.index("upfront")


def _row(start="2bd", tenor="5y", notional=NOTIONAL, delta="", fix_rate="", pay_rec="PAY", end=None,
         traded_rate="", coupon=""):
    return [1, "", notional, delta, start, tenor, end, fix_rate, "PA", "act/365fixed", "JSCC", "PA",
            "STD", traded_rate, coupon, pay_rec]


class PricingTableTest(unittest.TestCase):
    def setUp(self):
        market._cache.clear()
        self.rt = _rt_range()
        self.curves = udf_common._market(self.rt, udf_common._today())
        self.spot = self.curves.spot_date

    def _expected(self, start, tenor, notional, pay_rec, fix_rate=None, delta_mm=None):
        """1行用のUDFと同じ組み立てをriskの関数で直接計算する(比較の基準)。"""
        terms = SwapTerms(start, CONV, tenor=tenor)
        params = SwapParams(terms, float(notional), pay_rec, fix_rate=fix_rate)
        par = price(self.curves.base, SwapParams(terms, 1.0, pay_rec))
        resolved = resolve_params(self.curves, params)
        adj = "" if delta_mm is None else solve_notional_for_target_delta(delta_mm * 1e6, par.annuity, pay_rec)
        return [
            par.target_fixrate,
            price(self.curves.base, resolved).pv,
            parallel_delta(self.curves, resolved) / 1e6,
            annuity_delta(par.annuity, float(notional), pay_rec) / 1e6,
            adj,
        ]

    def _assert_row(self, actual, expected):
        self.assertEqual(actual[5], "")
        # fixrate(%)・delta(annuity)(百万円)は1e-9、PV(円)・adj_notional(円)は想定元本100億円で0.01円。
        # delta(bump)は0.1bpのPV差分を10倍するので、PVの最下位のずれも10倍になる(1e-8百万円=0.01円)
        for value, want, tol in zip(actual[:5], expected, (1e-9, 0.01, 1e-8, 1e-9, 0.01)):
            if want == "":
                self.assertEqual(value, "")
            else:
                self.assertAlmostEqual(value, want, delta=tol)

    def test_rows_match_per_row_pricing(self):
        result = udf.PricingTable([
            _HEADER,
            _row(start="2bd", tenor="5y"),
            _row(start="1y", tenor="10y", pay_rec="REC", fix_rate=1.5, delta=3.0),
            _row(start="2bd", tenor="30y", notional=5_000_000_000, delta=-2.0),
        ], self.rt, udf_common._today())
        self.assertEqual(result[0], list(table.OUTPUT_HEADER))
        self.assertEqual(len(result), 4)
        self._assert_row(result[1], self._expected(self.spot, "5y", NOTIONAL, "PAY"))
        self._assert_row(result[2], self._expected(
            forward_start_date(self.spot, "1y"), "10y", NOTIONAL, "REC", fix_rate=1.5, delta_mm=3.0))
        self._assert_row(result[3], self._expected(self.spot, "30y", 5_000_000_000, "PAY", delta_mm=-2.0))

    def test_matches_single_row_udfs(self):
        """1行用のUDF(FairRate等)とPricingTableは同じ部品を使い、同じ値になる。"""
        row = _row(start="2bd", tenor="7y", fix_rate=1.2, delta=1.0)
        result = udf.PricingTable([_HEADER, row], self.rt, udf_common._today())[1]
        conv = ("PA", "act/365fixed", "PA", "STD")
        self.assertEqual(result[0], udf.FairRate("2bd", "7y", None, *conv, self.rt, udf_common._today()))
        self.assertEqual(result[1], udf.SwapPV("2bd", "7y", None, *conv, NOTIONAL, "PAY", 1.2, self.rt, udf_common._today()))
        self.assertEqual(result[2], udf.SwapDelta("2bd", "7y", None, *conv, NOTIONAL, "PAY", 1.2, self.rt, udf_common._today()))
        self.assertEqual(result[3], udf.SwapAnnuityDelta("2bd", "7y", None, *conv, NOTIONAL, "PAY", self.rt, udf_common._today()))
        self.assertEqual(result[4], udf.NotionalForDelta(1.0, "2bd", "7y", None, *conv, "PAY", self.rt, udf_common._today()))

    def test_rows_without_tenor_or_end_are_blank(self):
        """規約の列(既定値・数式)やstartが入っていても、tenorもendも空欄の行は計算しない。"""
        result = udf.PricingTable([
            _HEADER, _row(tenor=""), _row(tenor=None), [None] * len(_HEADER), [],
            _row(tenor="", end=date(2031, 11, 20)), _row(),
        ], self.rt, udf_common._today())
        for r in result[1:5]:
            self.assertEqual(r, [""] * len(table.OUTPUT_HEADER))
        self.assertIsInstance(result[5][0], float)  # endだけの行
        self.assertIsInstance(result[6][0], float)

    def test_extra_flag_column_is_ignored(self):
        """列は見出し名で探すので、表に旧来のflag列が残っていても値は変わらない。"""
        result = udf.PricingTable([["flag"] + _HEADER, [0] + _row(delta=1.0)], self.rt, udf_common._today())
        self.assertEqual(result, udf.PricingTable([_HEADER, _row(delta=1.0)], self.rt, udf_common._today()))

    def test_blank_notional_and_delta_leave_their_columns_blank(self):
        result = udf.PricingTable([_HEADER, _row(notional="", delta="")], self.rt, udf_common._today())[1]
        self.assertIsInstance(result[0], float)
        self.assertEqual(result[1:], [""] * (len(table.OUTPUT_HEADER) - 1))

    def test_row_error_goes_to_message_and_other_rows_are_priced(self):
        result = udf.PricingTable([
            _HEADER,
            _row(start="XYZ"),  # 起算日を解釈できない → その行は全部空欄
            _row(pay_rec="XXX", delta=1.0),  # パーレートは出る、PV・adj_notionalは空欄
            _row(),
        ], self.rt, udf_common._today())
        self.assertEqual(result[1][:5], [""] * 5)
        self.assertIn("日付として解釈できません", result[1][5])
        self.assertIsInstance(result[2][0], float)
        self.assertEqual(result[2][1:5], ["", "", "", ""])
        self.assertIn("PV/delta", result[2][5])
        self.assertIn("adj_notional", result[2][5])
        self.assertIsInstance(result[3][1], float)
        self.assertEqual(result[3][5], "")

    def test_columns_are_found_by_header(self):
        order = list(reversed(range(len(_HEADER))))
        result = udf.PricingTable(
            [[_HEADER[i] for i in order], [_row(delta=1.0)[i] for i in order]], self.rt, udf_common._today(),
        )
        self.assertEqual(result, udf.PricingTable([_HEADER, _row(delta=1.0)], self.rt, udf_common._today()))

    def test_missing_header_is_reported(self):
        with self.assertRaisesRegex(ValueError, "pay/rec"):
            udf.PricingTable([_HEADER[:-1]], self.rt, udf_common._today())

    def test_three_evaluations_per_row(self):
        """par・PV・パラレルの3回(1行用のUDFを5つ並べると7回)。"""
        # パラレルはrisk.parallel_deltaの中で評価する(risk.price)ので、両方を数える
        with mock.patch.object(measures, "price", wraps=measures.price) as spy,                 mock.patch.object(risk, "price", wraps=risk.price) as risk_spy:
            udf.PricingTable([_HEADER, _row(delta=1.0), _row(fix_rate=1.0)], self.rt, udf_common._today())
        self.assertEqual(spy.call_count + risk_spy.call_count, 6)

    def test_upfront_does_not_add_evaluations(self):
        row = _row(delta=1.0, traded_rate=1.0, coupon=1.25)
        with mock.patch.object(measures, "price", wraps=measures.price) as spy,                 mock.patch.object(risk, "price", wraps=risk.price) as risk_spy:
            udf.PricingTable([_HEADER, row], self.rt, udf_common._today())
        self.assertEqual(spy.call_count + risk_spy.call_count, 3)


class RecouponTest(unittest.TestCase):
    """リクーポン(traded rate・coupon → upfront)。"""

    def setUp(self):
        market._cache.clear()
        self.rt = _rt_range()
        self.curves = udf_common._market(self.rt, udf_common._today())
        spot = self.curves.spot_date
        self.spot_df = self.curves.base.curve.discount(ql.Date(spot.day, spot.month, spot.year))

    def _table(self, *rows):
        return udf.PricingTable([_HEADER, *rows], self.rt, udf_common._today())[1:]

    def _expected(self, start, tenor, notional, pay_rec, traded_rate, coupon):
        """QuantLibでcoupon・traded rateそれぞれの固定金利で組んだPVの差。受け取りを+にしてスポット日へ。"""
        terms = SwapTerms(start, CONV, tenor=tenor)
        pv = lambda rate: price(self.curves.base, SwapParams(terms, float(notional), pay_rec, fix_rate=rate)).pv  # noqa: E731
        return -(pv(coupon) - pv(traded_rate)) / self.spot_df

    def test_upfront_matches_quantlib_pv_difference(self):
        spot = self.curves.spot_date
        cases = [
            (_row(tenor="5y", traded_rate=0.9876, coupon=1.0), (spot, "5y", NOTIONAL, "PAY", 0.9876, 1.0)),
            (_row(tenor="10y", pay_rec="REC", traded_rate=1.4321, coupon=1.25),
             (spot, "10y", NOTIONAL, "REC", 1.4321, 1.25)),
            (_row(start="1y", tenor="10y", notional=5_000_000_000, traded_rate=1.8, coupon=2.0),
             (forward_start_date(spot, "1y"), "10y", 5_000_000_000, "PAY", 1.8, 2.0)),
        ]
        result = self._table(*(row for row, _ in cases))
        for r, (_, args) in zip(result, cases):
            self.assertEqual(r[MESSAGE], "")
            self.assertAlmostEqual(r[UPFRONT], self._expected(*args), delta=0.01)  # 想定元本100億円で0.01円

    def test_sign_follows_pay_rec(self):
        """PAYでcoupon<traded rateなら支払い(−)、RECなら受け取り(+)。同じ額で符号だけが逆。"""
        pay, rec = self._table(_row(traded_rate=1.0, coupon=0.5), _row(pay_rec="REC", traded_rate=1.0, coupon=0.5))
        self.assertLess(pay[UPFRONT], 0)
        self.assertAlmostEqual(rec[UPFRONT], -pay[UPFRONT], delta=1e-6)

    def test_same_coupon_is_zero(self):
        (r,) = self._table(_row(traded_rate=1.1, coupon=1.1))
        self.assertEqual(r[UPFRONT], 0.0)

    def test_upfront_does_not_change_other_columns(self):
        with_recoupon, without = self._table(_row(delta=1.0, traded_rate=1.0, coupon=1.2), _row(delta=1.0))
        self.assertEqual(with_recoupon[:UPFRONT], without[:UPFRONT])
        self.assertEqual(without[UPFRONT], "")

    def test_missing_input_is_row_message(self):
        no_coupon, no_notional, bad_pay_rec = self._table(
            _row(traded_rate=1.0), _row(notional="", traded_rate=1.0, coupon=1.0),
            _row(pay_rec="XXX", traded_rate=1.0, coupon=1.0),
        )
        for r, word in ((no_coupon, "coupon"), (no_notional, "notional"), (bad_pay_rec, "upfront")):
            self.assertEqual(r[UPFRONT], "")
            self.assertIn("upfront", r[MESSAGE])
            self.assertIn(word, r[MESSAGE])
        self.assertIsInstance(no_coupon[1], float)  # 他の列は計算される


if __name__ == "__main__":
    unittest.main()
