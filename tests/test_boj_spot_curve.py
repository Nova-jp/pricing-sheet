"""
配布用ブック BojSpotCurve.xlsx の組み方(engine/boj/spot_curve.py)のテスト。

- 会合スワップ・フォワード(1y1y等)・任意の節目が、QuantLibの評価(price_swap)で入力レートに機械精度で戻ること
- ブックと同じ日付の作り方(quote_dates)が、QuantLibのOIS(MakeOIS)のスケジュールと一致すること
  (評価日を2年分ずらし、月末・休日・うるう年をまたぐ)
- スポットのパーレートの式(par_rate)がQuantLibの評価と一致すること
- 最後の会合が1年に届かない場合・任意の節目(12x6・18M)・カーブの中に入る入力・解けない入力の扱い

日付は2026-10-02時点の会合の日程(決定日)、レートは架空。
実行方法: python -m unittest tests.test_boj_spot_curve -v
"""

import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import QuantLib as ql  # noqa: E402

from engine.boj.spot_curve import (  # noqa: E402
    STATUS_INSIDE, STATUS_NOT_SOLVABLE, STATUS_USED, Quote, build_spot_curve, output_tenors, par_rate, quote_dates,
)
from engine.common.market_data import Market  # noqa: E402
from engine.common.swap_pricer import _build_swap, price_swap  # noqa: E402
from engine.common.terms import STANDARD, SwapTerms  # noqa: E402

D = date.fromisoformat
TRADE = D("2026-10-02")  # 金曜。スポット日は 2026-10-06
DECISIONS = [D(x) for x in (
    "2026-10-30", "2026-12-18", "2027-01-22", "2027-03-18", "2027-04-28", "2027-06-11",
    "2027-07-22", "2027-09-22", "2027-10-29", "2027-12-17",
)]
RATES = [1.2275, 1.265, 1.465, 1.5575, 1.68625, 1.76375, 1.85625, 1.94, 2.0125, 2.0875]
FORWARDS = [Quote("1y1y", 12, 12, 2.15), Quote("2y1y", 24, 12, 2.30), Quote("3y1y", 36, 12, 2.42)]
TOL_PCT = 1e-8


def _add_months(d, months):
    return (ql.Date.from_date(d) + ql.Period(months, ql.Months)).to_date()


def _ql_par(curve, start, *, tenor=None, end=None):
    index = ql.Tonar(curve.quantlib_curve())
    market = Market(curve.trade_date, curve.quantlib_curve(), index)
    return price_swap(market, SwapTerms(start, STANDARD, tenor=tenor, end=end), notional=1.0, pay_rec="PAY").target_fixrate


def _ql_forward(curve, start, end):
    return curve.quantlib_curve().forwardRate(
        ql.Date.from_date(start), ql.Date.from_date(end), ql.Actual365Fixed(), ql.Continuous).rate()


class RepricingTest(unittest.TestCase):
    def _assert_inputs_reprice(self, curve):
        for m in curve.meetings:
            self.assertAlmostEqual(_ql_par(curve, m.start, end=m.end), m.rate, delta=TOL_PCT, msg=m.label)
        for qr in curve.quotes:
            if qr.status != STATUS_USED:
                continue
            q = qr.quote
            got = _ql_par(curve, _add_months(curve.spot_date, q.start_months), tenor=f"{q.length_months}m")
            self.assertAlmostEqual(got, q.rate, delta=TOL_PCT, msg=q.label)

    def test_meetings_and_forwards_reprice(self):
        curve = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS)
        self.assertEqual(curve.spot_date, D("2026-10-06"))
        self.assertEqual([m.label for m in curve.meetings], ["RD"] + [f"M{i}" for i in range(1, 10)])
        self.assertEqual(curve.meetings[1].start, D("2026-11-02"))  # 決定日の翌営業日
        self.assertEqual([qr.status for qr in curve.quotes], [STATUS_USED] * 3)
        self._assert_inputs_reprice(curve)

    def test_spot_par_rate_formula_matches_quantlib(self):
        curve = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS)
        for label, months in output_tenors():
            self.assertAlmostEqual(
                par_rate(curve, 0, months), _ql_par(curve, curve.spot_date, tenor=f"{months}m"), delta=TOL_PCT, msg=label)

    def test_forward_is_flat_from_last_meeting_to_2y(self):
        curve = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS)
        last, end2y = DECISIONS[-1], quote_dates(curve.spot_date, 12, 12)[-1]
        mid = last + (end2y - last) / 2
        self.assertAlmostEqual(_ql_forward(curve, last, mid), _ql_forward(curve, mid, end2y), delta=1e-12)

    def test_meetings_short_of_1y(self):
        # 会合が1年に届かない: 1y1yは最後の会合の満期→2Yを一定のフォワードで埋める(起算日 > 最後の節目)
        curve = build_spot_curve(TRADE, DECISIONS[:6], RATES[:6], FORWARDS)
        self.assertEqual([qr.status for qr in curve.quotes], [STATUS_USED] * 3)
        self._assert_inputs_reprice(curve)

    def test_optional_nodes(self):
        quotes = FORWARDS + [Quote("1y6m", 12, 6, 2.10), Quote("18M", 0, 18, 1.80), Quote("blank", 0, 6, None)]
        curve = build_spot_curve(TRADE, DECISIONS, RATES, quotes)
        statuses = {qr.quote.label: qr.status for qr in curve.quotes}
        # 18M(満期 2028-04)は 1y6m と同じ満期で後に処理され、カーブの中に入る
        self.assertEqual(statuses, {"1y1y": STATUS_USED, "2y1y": STATUS_USED, "3y1y": STATUS_USED,
                                    "1y6m": STATUS_USED, "18M": STATUS_INSIDE, "blank": ""})
        self._assert_inputs_reprice(curve)
        # 18Mだけを足す(年をまたぐ2回払い。1Yの利払い日は会合で決まっている)
        curve = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS + [Quote("18M", 0, 18, 1.80)])
        self.assertEqual(curve.quotes[-1].status, STATUS_USED)
        self._assert_inputs_reprice(curve)

    def test_blank_optional_rows_change_nothing(self):
        a = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS)
        b = build_spot_curve(TRADE, DECISIONS, RATES, FORWARDS + [Quote("", 12, 6, None), Quote("", 0, 18, None)])
        self.assertEqual(a.node_dates, b.node_dates)
        self.assertEqual(a.node_log_dfs, b.node_log_dfs)

    def test_not_solvable_and_inside(self):
        # 会合が1年に届かず1Yの利払い日が決まらない2回払い(18M)は解かない。1Y以内の1回払いはカーブの中
        quotes = [Quote("18M", 0, 18, 1.8), Quote("6M", 0, 6, 1.5)] + FORWARDS
        curve = build_spot_curve(TRADE, DECISIONS[:6], RATES[:6], quotes)
        statuses = [qr.status for qr in curve.quotes]
        self.assertEqual(statuses, [STATUS_NOT_SOLVABLE, STATUS_INSIDE, STATUS_USED, STATUS_USED, STATUS_USED])
        self._assert_inputs_reprice(curve)

    def test_meeting_rows_stop_at_first_gap(self):
        rates = RATES[:4] + [None] + RATES[5:]
        curve = build_spot_curve(TRADE, DECISIONS, rates, FORWARDS)
        self.assertEqual(len(curve.meetings), 4)


class DateTest(unittest.TestCase):
    def test_quote_dates_match_quantlib_schedule(self):
        # ブックの数式と同じ日付の作り方が、QuantLibのOIS(MakeOIS)のスケジュールと全て一致すること
        combos = [(0, m) for m in (1, 3, 6, 11, 12, 15, 18, 21, 24, 36, 48)] + [(12, 12), (24, 12), (36, 12), (12, 6), (18, 6)]
        from engine.common.curve import spot_date_for
        d = D("2026-01-01")
        while d <= D("2028-12-31"):
            spot = spot_date_for(d)
            for sm, lm in combos:
                terms = SwapTerms(_add_months(spot, sm), STANDARD, tenor=f"{lm}m")
                swap = _build_swap(ql.Tonar(), terms, 1.0, "PAY", 0.0)  # 一時オブジェクトのままだとスケジュールが消える
                expected = tuple(x.to_date() for x in swap.fixedSchedule().dates())
                self.assertEqual(quote_dates(spot, sm, lm), expected, msg=f"{d} {sm}x{lm}")
            d += timedelta(days=1)


if __name__ == "__main__":
    unittest.main()
