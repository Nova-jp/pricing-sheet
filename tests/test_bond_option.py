"""
現物オプション(engine/common/bond.py・engine/bond_option/)のテスト。

コミットするテストは架空の銘柄で、式の性質(端数処理・日数・利払日・パリティ・補間)を確かめる。
ユーザーのプライサー(正)のサンプル(data/bond_option_samples.toml、LSEGデータ・取引の実データを含むため
コミットしない)があるときだけ、プレミアムまでの全桁一致も確かめる。

実行方法:
    python -m unittest tests.test_bond_option -v
"""

import datetime
import math
import sys
import tempfile
import tomllib
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import QuantLib as ql

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.bond_option import udf as bo_udf  # noqa: E402
from engine.common import calendar_udf, new_issues, udf_common  # noqa: E402
from engine.common.bond import (  # noqa: E402
    Jgb, accrued_interest, coupon_dates, dollar_duration, price_from_simple_yield, settlement_date,
    simple_yield_from_price, truncate3, years_to_maturity,
)
from engine.common.conventions import CALENDAR  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord, code_from_ric  # noqa: E402
from engine.common.option.bond import pricer, vol  # noqa: E402
from engine.common.option.term import business_days, option_term  # noqa: E402

SAMPLES = REPO_ROOT / "data" / "bond_option_samples.toml"
BOND = Jgb(2.0, date(2031, 3, 20))  # 架空の5年債(利払 3/20・9/20)


class TruncateTest(unittest.TestCase):
    def test_truncates_to_three_decimals(self):
        self.assertEqual(truncate3(91.3019), 91.301)
        self.assertEqual(truncate3(1.8759999), 1.875)

    def test_float_noise_does_not_drop_a_digit(self):
        self.assertEqual(truncate3(0.1 + 0.2 + 91.0), 91.3)  # 91.30000000000001
        self.assertEqual(truncate3(91.30099999999999), 91.301)

    def test_negative_truncates_toward_zero(self):
        """ExcelのROUNDDOWNと同じく0に近い側(暫定。docs/roadmap.mdの14 #4)。"""
        self.assertEqual(truncate3(-0.1234), -0.123)


class SimpleYieldTest(unittest.TestCase):
    def test_price_and_yield_round_trip_within_truncation(self):
        start = date(2026, 10, 19)
        for y in (0.5, 1.5, 3.0, 4.0):
            p = price_from_simple_yield(BOND, y, start)
            back = simple_yield_from_price(BOND, p, start)
            self.assertLessEqual(abs(back - y), 0.002, (y, p, back))

    def test_par_when_yield_equals_coupon(self):
        self.assertEqual(price_from_simple_yield(BOND, 2.0, date(2026, 10, 19)), 100.0)

    def test_formula(self):
        start = date(2026, 10, 19)
        n = years_to_maturity(BOND, start)
        expected = (2.0 + 100 / n) / (2.5 + 100 / n) * 100
        self.assertEqual(price_from_simple_yield(BOND, 2.5, start), math.floor(expected * 1000) / 1000)

    def test_leap_day_is_excluded(self):
        # 2028-02-29 をまたぐ: 暦日 366日 → うるう日除き 365日 = 1年
        self.assertEqual(years_to_maturity(Jgb(1.0, date(2028, 10, 19)), date(2027, 10, 19)), 1.0)

    def test_start_on_or_after_maturity_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "償還日"):
            price_from_simple_yield(BOND, 1.0, BOND.maturity)


class AccruedAndCouponTest(unittest.TestCase):
    def test_accrued_is_calendar_days_over_365(self):
        self.assertAlmostEqual(accrued_interest(BOND, date(2026, 10, 19)), 2.0 * 29 / 365, places=12)

    def test_zero_on_coupon_date(self):
        self.assertAlmostEqual(accrued_interest(BOND, date(2026, 9, 20)), 0.0, places=12)

    def test_irregular_first_period_counts_from_nominal_coupon_date(self):
        # 発行日が名目の利払日(8/1)より後でも、経過利子は名目の利払日から数える
        bond = Jgb(1.5, date(2028, 8, 1))
        self.assertAlmostEqual(accrued_interest(bond, date(2026, 10, 19)), 1.5 * 79 / 365, places=12)

    def test_coupon_dates_between(self):
        self.assertEqual(coupon_dates(BOND, date(2026, 10, 19), date(2027, 4, 20)), [date(2027, 3, 20)])
        self.assertEqual(coupon_dates(BOND, date(2026, 10, 19), date(2026, 11, 18)), [])

    def test_coupon_dates_are_not_holiday_adjusted(self):
        # 2027-03-20 は土曜(春分の日の前後)でもずらさない
        self.assertIn(date(2027, 3, 20), coupon_dates(BOND, date(2027, 1, 1), date(2027, 12, 31)))

    def test_settlement_skips_holidays(self):
        self.assertEqual(settlement_date(date(2026, 10, 16), 1), date(2026, 10, 19))  # 金→月
        self.assertEqual(settlement_date(date(2026, 11, 2), 1), date(2026, 11, 4))  # 11/3 文化の日


class ForwardTest(unittest.TestCase):
    S0 = date(2026, 10, 19)

    def test_zero_repo_without_coupon_keeps_dirty_price(self):
        fwd = pricer.forward_price(BOND, 99.0, self.S0, date(2026, 11, 18), 0.0)
        self.assertAlmostEqual(fwd.dirty, 99.0 + accrued_interest(BOND, self.S0), places=12)
        self.assertAlmostEqual(fwd.clean, fwd.dirty - accrued_interest(BOND, date(2026, 11, 18)), places=12)

    def test_formula_with_coupon_in_between(self):
        se, r = date(2027, 4, 20), 20.0
        fwd = pricer.forward_price(BOND, 99.0, self.S0, se, r)
        dirty = (99.0 + accrued_interest(BOND, self.S0)) * (1 + 0.2 * (se - self.S0).days / 365)
        dirty -= 1.0 * (1 + 0.2 * (se - date(2027, 3, 20)).days / 365)
        self.assertAlmostEqual(fwd.dirty, dirty, places=12)

    def test_forward_settle_before_spot_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "スポット受渡日"):
            pricer.forward_price(BOND, 99.0, self.S0, date(2026, 10, 1), 1.0)

    def test_duration(self):
        fwd = pricer.forward_price(BOND, 99.0, self.S0, date(2026, 11, 18), 0.5)
        d = pricer.forward_duration(BOND, fwd.dirty, date(2026, 11, 18))
        self.assertEqual(d.compound_yield, truncate3(d.compound_yield))  # 小数3桁で切り捨て済み
        self.assertAlmostEqual(d.modified_duration, d.dollar_duration / fwd.dirty * 100, places=12)
        self.assertTrue(4.0 < d.modified_duration < 4.5, d)  # 残存約4.3年

    def test_convexity_is_slope_of_dollar_duration(self):
        """F12: d²P/dy² は同じ利回りでの DD(= −dP/dy)の傾きの符号を変えたもの(どちらもQuantLib)。"""
        se = date(2026, 11, 18)
        d = pricer.forward_duration(BOND, pricer.forward_price(BOND, 99.0, self.S0, se, 0.5).dirty, se)
        h = 0.01
        slope = (dollar_duration(BOND, d.compound_yield - h, se) - dollar_duration(BOND, d.compound_yield + h, se)) / (2 * h)
        self.assertGreater(d.dollar_convexity, 0)
        self.assertAlmostEqual(d.dollar_convexity, slope, delta=abs(slope) * 1e-4)

    def test_spot_duration_matches_position_sheet(self):
        """BondOptionのデルタ・ガンマの換算(スポットの利回り1bp)は、PositionSheetの現物の dP・d2P と同じ値。"""
        from engine.position.bonds import _yield_risk
        dirty = 99.0 + accrued_interest(BOND, self.S0)
        spot = pricer.spot_duration(BOND, dirty, self.S0)
        _, md, cx = _yield_risk(BOND, dirty, self.S0)
        self.assertAlmostEqual(-spot.dollar_duration / 100, -md * dirty * 1e-4, places=12)
        self.assertAlmostEqual(spot.dollar_convexity / 1e4, cx * dirty * 1e-8, places=12)

    def test_spot_greeks_match_a_spot_yield_bump(self):
        """Δ × DD/100・Γ × (DD/100)² + Δ × CX/10⁴ が、スポットの利回りを動かして先渡・プレミアムを計算し直した差分に合う
        (先渡と現物の単価の比 1 + レポ × 期間 は1とみなすので、その分だけ違う)。"""
        from engine.common.bond import compound_yield, dirty_price
        se, repo, h = date(2027, 4, 20), 1.5, 1.0
        ai = accrued_interest(BOND, self.S0)
        y = compound_yield(BOND, 99.0 + ai, self.S0, truncate=False)
        spot = pricer.spot_duration(BOND, 99.0 + ai, self.S0)

        def forward(bp):
            return pricer.forward_price(BOND, dirty_price(BOND, y + bp / 100, self.S0) - ai, self.S0, se, repo).clean

        growth = 1 + repo / 100 * (se - self.S0).days / 365
        for kind in ("CALL", "PUT"):
            g = pricer.black_greeks(kind, forward(0), 99.0, 3.0, 0.5)
            up, mid, down = (pricer.black_premium(kind, forward(b), 99.0, 3.0, 0.5) for b in (h, 0, -h))
            dp = spot.dollar_duration / 100 * growth
            self.assertAlmostEqual((up - down) / (2 * h), -g.delta * dp, delta=abs(g.delta * dp) * 1e-3)
            gamma = g.gamma * dp ** 2 + g.delta * spot.dollar_convexity / 1e4 * growth
            self.assertAlmostEqual((up - 2 * mid + down) / h ** 2, gamma, delta=abs(gamma) * 1e-2)


class OptionTest(unittest.TestCase):
    def test_term_is_business_days_over_252(self):
        # 2026-10-16 → 2026-11-16: 11/3が祝日で20営業日
        self.assertEqual(option_term(date(2026, 10, 16), date(2026, 11, 16)), 20 / 252)

    def test_put_call_parity_without_discounting(self):
        f, k, v, t = 99.5, 99.0, 4.0, 0.25
        call = pricer.black_premium("Call", f, k, v, t)
        put = pricer.black_premium("put", f, k, v, t)
        self.assertAlmostEqual(call - put, f - k, places=12)

    def test_zero_vol_is_intrinsic(self):
        self.assertAlmostEqual(pricer.black_premium("C", 99.5, 99.0, 0.0, 0.25), 0.5, places=12)

    def test_unknown_type_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Call/Put"):
            pricer.black_premium("straddle", 99.5, 99.0, 4.0, 0.25)


class ItmBuyWriteTest(unittest.TestCase):
    F, V, T = 99.95, 3.0, 40 / 252

    def test_strike_plus_premium_is_the_purchase_price(self):
        target = 100.0
        k = pricer.itm_buy_write_strike(self.F, target, self.V, self.T)
        self.assertEqual(k, truncate3(k))
        self.assertLess(k, self.F)  # イン・ザ・マネーのコール
        # 切り捨て前の解は k と k+0.001 の間にある(f(K)=K+C(K)は単調増加)
        f = lambda x: x + pricer.black_premium("Call", self.F, x, self.V, self.T)  # noqa: E731
        self.assertLessEqual(f(k), target)
        self.assertGreater(f(k + 0.001), target)

    def test_no_solution_when_carry_is_negative(self):
        with self.assertRaisesRegex(ValueError, "キャリーが負"):
            pricer.itm_buy_write_strike(100.05, 100.0, self.V, self.T)

    def test_zero_vol_strike_is_the_purchase_price(self):
        self.assertEqual(pricer.itm_buy_write_strike(self.F, 100.0, 0.0, self.T), 100.0)


class ExpiryDayTest(unittest.TestCase):
    """T = 0(満期日の当日): 時間価値なし。エラーにせず、本源的価値とそのグリークスにする。"""
    F, V = 100.0, 5.0

    def test_premium_is_intrinsic(self):
        self.assertEqual(pricer.black_premium("Call", self.F, 99.0, self.V, 0.0), 1.0)
        self.assertEqual(pricer.black_premium("Call", self.F, 101.0, self.V, 0.0), 0.0)
        self.assertEqual(pricer.black_premium("Put", self.F, 101.0, self.V, 0.0), 1.0)
        self.assertEqual(pricer.black_premium("Put", self.F, 99.0, self.V, 0.0), 0.0)
        with self.assertRaises(ValueError):
            pricer.black_premium("Call", self.F, 99.0, self.V, -1 / 252)

    def test_greeks(self):
        # (種類, ストライク) → デルタ。ITMは±1、OTMとATMは0(QuantLibの標準偏差0はOTMのプットのデルタを1にする)
        for kind, k, delta in (("Call", 99.0, 1.0), ("Call", 100.0, 0.0), ("Call", 101.0, 0.0),
                               ("Put", 101.0, -1.0), ("Put", 100.0, 0.0), ("Put", 99.0, 0.0)):
            with self.subTest(kind=kind, strike=k):
                g = pricer.black_greeks(kind, self.F, k, self.V, 0.0)
                self.assertEqual(g.delta, delta)
                self.assertEqual((g.gamma, g.vega, g.theta), (0.0, 0.0, 0.0))
                self.assertEqual(g.premium, pricer.black_premium(kind, self.F, k, self.V, 0.0))

    def test_one_day_theta_ends_at_intrinsic(self):
        # 前営業日のセータ = 満期日(T = 0)の本源的価値 − 前営業日のプレミアム
        g = pricer.black_greeks("Call", self.F, 99.5, self.V, 1 / 252)
        self.assertAlmostEqual(g.premium + g.theta, pricer.black_premium("Call", self.F, 99.5, self.V, 0.0), places=12)

    def test_no_implied_vol(self):
        with self.assertRaisesRegex(ValueError, "時間価値"):
            pricer.implied_price_vol("Call", self.F, 99.0, 1.2, 0.0)

    def test_itm_buy_write_and_range_forward(self):
        self.assertEqual(pricer.itm_buy_write_strike(100.7, 100.81, self.V, 0.0), 100.81)  # K + 0 = 購入単価
        self.assertEqual(pricer.range_forward_strike("Call", 101.0, self.F, self.V, self.V, 0.0), 99.0)  # C = P = 1
        self.assertEqual(pricer.range_forward_strike("Put", 99.0, self.F, self.V, self.V, 0.0), 101.0)

    def test_vol_grid_on_the_expiry_day(self):
        grid = {20.0: [(10.0, 60.0)], 60.0: [(10.0, 50.0)]}
        d = date(2026, 12, 22)
        self.assertEqual(vol.grid_vol(grid, d, d, date(2036, 9, 20), "Daily"), 60.0)  # 一番短い満期の値
        with self.assertRaisesRegex(ValueError, "過ぎています"):
            vol.grid_vol(grid, date(2026, 12, 23), d, date(2036, 9, 20), "Daily")


class RangeForwardTest(unittest.TestCase):
    """プットを買いコールを売る組。ネットの受け取り C(Kc) − P(Kp) = 目標 になるストライクを解く。"""
    F, T = 100.2, 63 / 252
    CV, PV = 3.0, 3.3  # 脚ごとの価格ボラ(スキュー)

    def _net(self, kc, kp):
        return pricer.black_premium("Call", self.F, kc, self.CV, self.T) - pricer.black_premium(
            "Put", self.F, kp, self.PV, self.T)

    def test_solve_call_is_zero_cost(self):
        kp = 99.5
        kc = pricer.range_forward_strike("Call", kp, self.F, self.CV, self.PV, self.T)
        self.assertEqual(kc, truncate3(kc))
        # 切り捨て前の解は kc と kc+0.001 の間(Cは単調減少なので、kcでは受け取り ≥ 0、kc+0.001では < 0)
        self.assertGreaterEqual(self._net(kc, kp), 0)
        self.assertLess(self._net(kc + 0.001, kp), 0)

    def test_solve_put_is_zero_cost(self):
        kc = 100.9
        kp = pricer.range_forward_strike("Put", kc, self.F, self.CV, self.PV, self.T)
        self.assertLess(kp, self.F)
        self.assertGreaterEqual(self._net(kc, kp), 0)
        self.assertLess(self._net(kc, kp + 0.001), 0)

    def test_target_net_received(self):
        kp = pricer.range_forward_strike("Put", 100.9, self.F, self.CV, self.PV, self.T, 0.05)
        self.assertGreaterEqual(self._net(100.9, kp), 0.05)
        self.assertLess(self._net(100.9, kp + 0.001), 0.05)

    def test_solve_back_and_forth(self):
        kc = pricer.range_forward_strike("Call", 99.5, self.F, self.CV, self.PV, self.T)
        self.assertAlmostEqual(pricer.range_forward_strike("Put", kc, self.F, self.CV, self.PV, self.T), 99.5,
                               delta=0.0015)

    def test_no_solution(self):
        with self.assertRaisesRegex(ValueError, "ストライクがありません"):
            pricer.range_forward_strike("Put", 100.9, self.F, self.CV, self.PV, self.T, 1.0)  # 受け取りが大きすぎ
        with self.assertRaisesRegex(ValueError, "Call/Put"):
            pricer.range_forward_strike("", 99.5, self.F, self.CV, self.PV, self.T)


class VolTest(unittest.TestCase):
    T0 = date(2026, 10, 16)
    ROWS = [
        ["1Mx1Y", "R", 40.0], ["1Mx5Y", "R", 60.0], ["1Mx10Y", "R", 80.0],
        ["1Yx1Y", "R", 50.0], ["1Yx5Y", "R", 70.0], ["1Yx10Y", "R", "#N/A"],
        ["2Yx5Y", "R", None],  # 値の無い満期は使わない
    ]

    def _vol(self, expiry, maturity):
        return vol.bond_option_vol(self.ROWS, self.T0, expiry, maturity)

    def test_on_pillar(self):
        self.assertAlmostEqual(self._vol(date(2026, 11, 16), date(2031, 11, 16)), 60.0, places=9)

    def test_linear_in_tenor(self):
        # 残存7.5年: 1Mの 5Y(60)と10Y(80)の中間 → 70
        self.assertAlmostEqual(self._vol(date(2026, 11, 16), date(2034, 5, 17)), 70.0, delta=0.01)

    def test_flat_outside_the_grid(self):
        self.assertAlmostEqual(self._vol(date(2026, 10, 30), date(2027, 10, 30)), 40.0, delta=0.05)  # 1M未満・1Y未満
        self.assertAlmostEqual(self._vol(date(2026, 11, 16), date(2056, 11, 16)), 80.0, places=9)  # 10Y超
        self.assertAlmostEqual(self._vol(date(2029, 10, 16), date(2034, 10, 16)), 70.0, places=9)  # 1Y超(2Yは値なし)

    def test_variance_interpolation_in_expiry(self):
        expiry, maturity = date(2027, 4, 16), date(2032, 4, 16)  # 6M満期、残存5年
        # 満期方向は営業日数(当日を含む)。格子の点はスワップションの満期日(1M=11/16、1Y=2027/10/18(10/16は土曜))
        t = business_days(self.T0, expiry)
        t1, t2 = business_days(self.T0, date(2026, 11, 16)), business_days(self.T0, date(2027, 10, 18))
        w = 60.0 ** 2 * t1 + (70.0 ** 2 * t2 - 60.0 ** 2 * t1) * (t - t1) / (t2 - t1)
        self.assertAlmostEqual(self._vol(expiry, maturity), math.sqrt(w / t), places=9)

    def test_missing_points_are_skipped_in_tenor(self):
        # 1Yの10Yは#N/A → 1Yは5Yまでの点で平らに延ばす
        self.assertAlmostEqual(self._vol(date(2027, 10, 16), date(2037, 10, 16)), 70.0, places=9)

    def test_feed_rows_with_premium_and_db_rows(self):
        # フィードの行は [銘柄, RIC, vol, プレミアム](volは3列目、最後の列はプレミアム)。DBの行は [銘柄, vol]
        expiry, maturity = date(2026, 11, 16), date(2031, 11, 16)
        feed = [r + [999.0] for r in self.ROWS]
        db = [[r[0], r[2]] for r in self.ROWS]
        self.assertAlmostEqual(vol.bond_option_vol(feed, self.T0, expiry, maturity), 60.0, places=9)
        self.assertAlmostEqual(vol.bond_option_vol(db, self.T0, expiry, maturity), 60.0, places=9)

    def test_bad_label_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "満期x原資産"):
            vol.bond_option_vol([["10Y", "R", 1.0]], self.T0, date(2026, 11, 16), date(2031, 11, 16))

    def test_empty_grid_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "格子に値がありません"):
            vol.bond_option_vol([["1Mx1Y", "R", "#N/A"]], self.T0, date(2026, 11, 16), date(2031, 11, 16))


class JgbSourceTest(unittest.TestCase):
    def test_code_from_ric(self):
        self.assertEqual(code_from_ric("JP03800067="), "JB380")
        self.assertEqual(code_from_ric("JP04870042="), "JN487")
        self.assertEqual(code_from_ric("JP00150054="), "JU15")
        self.assertIsNone(code_from_ric("JP03800067=JCL"))
        self.assertIsNone(code_from_ric("JP03800099="))


class UdfTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self._tmp.name) / "historical.db")
        self.store.save_jgb_bonds([JgbRecord("JS999", "JP09990045=", "XX", 2.0, date(2031, 3, 20))])
        self.store.save_jgb_closes([JgbClose(date(2026, 10, 15), "JS999", 2.10), JgbClose(date(2026, 10, 16), "JS999", 2.12)])
        patcher = mock.patch.object(udf_common, "_historical_store", lambda: self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def test_master(self):
        self.store.save_jgb_bonds([JgbRecord("JN998", "JP09980042=", "YY", 0.5, date(2028, 3, 1))])
        with mock.patch.object(new_issues, "NEW_ISSUES_PATH", Path(self._tmp.name) / "none.toml"):  # 新発債なし
            master = bo_udf.JgbMaster(date(2026, 10, 19))
        self.assertEqual(
            master,
            [
                ["JN998", 0.5, date(2028, 3, 1), "", "", "JP09980042=", "YY", ""],  # 引け値なし → 空欄
                ["JS999", 2.0, date(2031, 3, 20), 2.12, date(2026, 10, 16), "JP09990045=", "XX", ""],
            ],
        )
        self.assertEqual(bo_udf.JgbMaster(date(2026, 10, 15))[1][3:5], [2.10, date(2026, 10, 15)])

    def test_holidays(self):
        self.assertEqual(
            calendar_udf.JapanHolidays(date(2026, 11, 1), date(2026, 11, 30)), [[date(2026, 11, 3)], [date(2026, 11, 23)]],
        )

    def test_dates_only(self):
        """満期・償還日の欄にスワップ用のIMMコード等を通さない。"""
        with self.assertRaisesRegex(ValueError, "日付です"):
            bo_udf.JgbForwardRisk(2.0, "M31", 100.0, date(2026, 11, 18))

    def test_row_chain(self):
        """シートの1行と同じ組み合わせ(UDFの部分)が計算できる。利率・償還日はセルの値で渡す。"""
        t0, expiry, se = date(2026, 10, 16), date(2026, 11, 16), date(2026, 11, 18)
        md = bo_udf.JgbForwardRisk(2.0, date(2031, 3, 20), 100.5, se)[0][2]
        normal = bo_udf.SwaptionVol([["1Mx1Y", "R", 40.0], ["1Mx10Y", "R", 80.0]], t0, expiry, date(2031, 3, 20))
        price_vol = normal / math.sqrt(252) * math.sqrt(252) * md / 100
        premium = bo_udf.BlackPremium("Put", 100.0, 99.9, price_vol, 20 / 252)
        self.assertGreater(premium, 0.0)
        k = bo_udf.ItmBuyWriteStrike(99.95, 100.0, price_vol, 20 / 252)
        self.assertLess(k, 99.95)


class TableUdfTest(unittest.TestCase):
    """表UDFは1行用のUDFと同じ値を返し、1行の誤りで表全体をエラーにしない。"""

    T0 = date(2026, 10, 16)
    S0 = datetime.datetime(2026, 10, 19)  # スポット受渡日
    VOLS = [["1Mx1Y", "R", 40.0], ["1Mx10Y", "R", 80.0], ["", "", ""]]
    MAT = datetime.datetime(2031, 3, 20)  # xlwingsは日付をdatetimeで渡す

    def test_term_table(self):
        rows = bo_udf.OptionTermTable(
            ["JS999", None, "JS999", "JS999", "JS999"],
            [datetime.datetime(2026, 11, 16), None, datetime.datetime(2026, 10, 16), "M31",
             datetime.datetime(2026, 10, 15)], "Continuous", self.T0,
        )
        self.assertEqual(rows[0], [option_term(self.T0, date(2026, 11, 16))])
        self.assertEqual(rows[1], [""])  # 銘柄が空欄の行
        self.assertEqual(rows[2], [0.0])  # 満期日の当日は T = 0(本源的価値で評価する)
        self.assertIn("満期は日付です", rows[3][0])
        self.assertIn("過ぎています", rows[4][0])  # 満期を過ぎた行は理由の文字列

    def test_term_table_today_counts_the_remaining_time_of_the_day(self):
        # 取引日が今日なら今の時刻で数える(8:45はイブニングが済んで、引けより2/3日多い)。格子の補間も同じ時点
        expiry = datetime.datetime(2026, 11, 16)
        morning = datetime.datetime(2026, 10, 16, 8, 45)
        with mock.patch.object(udf_common, "_today", lambda: self.T0), \
                mock.patch.object(udf_common, "_now", lambda: morning):
            (t,), = bo_udf.OptionTermTable(["JS999"], [expiry], "Continuous", self.T0)
            normal = bo_udf.OptionMarketTable(["JS999"], [2.0], [self.MAT], [100.4], [self.S0], [100.5], [datetime.datetime(2026, 11, 18)],
                                              [expiry], self.VOLS, "Continuous", self.T0)[0][4]
        self.assertAlmostEqual(t, (business_days(self.T0, date(2026, 11, 16)) + 2 / 3) / 252, places=15)
        self.assertEqual(normal, vol.grid_vol(vol.build_grid(self.VOLS, morning), morning, date(2026, 11, 16), date(2031, 3, 20)))

    def test_term_table_matches_the_old_networkdays_formula(self):
        # 置き換える前のシートの式 NETWORKDAYS(TradeDate, 満期 − 1, Holidays)/252(両端を含む平日−祝日)と同じ値
        holidays = {d for d in (self.T0 + datetime.timedelta(n) for n in range(800)) if not CALENDAR.isBusinessDay(
            ql.Date.from_date(d)) and d.weekday() < 5}
        # 過去の評価日(今日でない日付)は引け時点で数える。休日の評価日は直前の営業日の引け(旧式とは違う)
        with mock.patch.object(udf_common, "_today", lambda: date(2100, 1, 1)):
            for start in (self.T0 + datetime.timedelta(n) for n in range(0, 370, 1)):
                expiries = [start + datetime.timedelta(n) for n in range(1, 400, 3)]
                rows = bo_udf.OptionTermTable(["JS999"] * len(expiries), expiries, "Continuous", start)
                t0 = start  # 休日なら直前の営業日
                while t0.weekday() >= 5 or t0 in holidays:
                    t0 -= datetime.timedelta(1)
                for te, (t,) in zip(expiries, rows):
                    old = sum(1 for n in range((te - t0).days) if (d := t0 + datetime.timedelta(n)).weekday() < 5
                              and d not in holidays)
                    self.assertEqual(t, old / 252, (start, te))

    def test_market_table(self):
        se = datetime.datetime(2026, 11, 18)
        rows = bo_udf.OptionMarketTable(
            ["JS999", None, "JS999"], [2.0, None, 2.0], [self.MAT, None, "M31"], [100.4, None, 100.4],
            [self.S0, None, self.S0], [100.5, "", 100.5],
            [se, None, se], [datetime.datetime(2026, 11, 16), None, datetime.datetime(2026, 11, 16)],
            self.VOLS, "Continuous", self.T0,
        )
        self.assertEqual(len(rows), 3)
        fwd = bo_udf.JgbForwardRisk(2.0, self.MAT, 100.5, se)[0]
        spot = pricer.spot_duration(BOND, 100.4, self.S0.date())
        expected = [fwd[0], spot.dollar_duration, fwd[2], spot.dollar_convexity,
            bo_udf.SwaptionVol(self.VOLS, self.T0, date(2026, 11, 16), self.MAT), ""]
        self.assertEqual(rows[0], expected)
        self.assertEqual(rows[1], [""] * 6)  # 銘柄が空欄の行
        self.assertEqual(rows[2][:5], [""] * 5)  # 償還日が日付でない行はその行だけエラー
        self.assertIn("償還日は日付です", rows[2][5])

    def test_market_table_without_vols_keeps_risk(self):
        rows = bo_udf.OptionMarketTable(
            ["JS999"], [2.0], [self.MAT], [100.4], [self.S0], [100.5], [datetime.datetime(2026, 11, 18)],
            [datetime.datetime(2026, 11, 16)], [["", "", ""]], "Continuous", self.T0,
        )
        self.assertNotEqual(rows[0][3], "")  # リスクは計算する
        self.assertEqual(rows[0][4], "")
        self.assertIn("Vol", rows[0][5])

    def test_daily_mode_term_and_vols_use_the_same_days(self):
        """TimeDecay = Daily: T は今日の翌営業日から満期日までの営業日数/252 で時刻を見ない。フィードの σ√T を同じ日数で
        割ったvol(SwaptionVolRows)で補間し、格子の満期の点も同じ数え方。"""
        from engine.common import swaption_vol_udf
        from engine.common.option.swaption import convert
        expiry = datetime.datetime(2026, 11, 16)
        stdev_rows = [["1Mx1Y", "R", 8.0, 30.0], ["1Mx10Y", "R", 16.0, 90.0], ["", "", "", ""]]
        outs = []
        for now in (datetime.datetime(2026, 10, 16, 8, 45), datetime.datetime(2026, 10, 16, 14, 0)):
            with mock.patch.object(udf_common, "_today", lambda: self.T0), \
                    mock.patch.object(udf_common, "_now", lambda: now):
                (t,), = bo_udf.OptionTermTable(["JS999"], [expiry], "Daily", self.T0)
                vols = swaption_vol_udf.SwaptionVolRows(stdev_rows, "Daily", self.T0)
                normal = bo_udf.OptionMarketTable(["JS999"], [2.0], [self.MAT], [100.4], [self.S0], [100.5],
                                                  [datetime.datetime(2026, 11, 18)], [expiry], vols, "Daily",
                                                  self.T0)[0][4]
                outs.append((t, vols, normal))
        self.assertEqual(outs[0], outs[1])  # 時刻で変わらない
        t, vols, normal = outs[0]
        days = business_days(self.T0, date(2026, 11, 16))  # 営業日の取引日・満期日なら引け時点と同じ日数
        self.assertEqual(t, days / 252)
        one_month = convert.underlying(self.T0, "1Mx1Y").expiry
        n1m = business_days(self.T0, one_month)
        self.assertAlmostEqual(vols[0][2], 8.0 / n1m ** 0.5 * 252 ** 0.5, places=12)
        self.assertEqual(vols[0][3], 30.0)  # プレミアムはそのまま
        self.assertEqual(vols[2], ["", "", "", ""])
        expected = vol.grid_vol(vol.build_grid(vols, self.T0, "Daily"), self.T0, date(2026, 11, 16),
                                date(2031, 3, 20), "Daily")
        self.assertEqual(normal, expected)
        with self.assertRaisesRegex(ValueError, "TimeDecay"):
            bo_udf.OptionTermTable(["JS999"], [expiry], "", self.T0)

    def test_swaption_vol_rows_continuous_matches_the_feed_vol(self):
        """Continuous では、σ√T を引け時点の日数で割った値 = フィード・朝バッチの vol と同じ。読めていない行はエラー。"""
        from engine.common import swaption_vol_udf
        from engine.common.option.swaption import convert
        with mock.patch.object(udf_common, "_today", lambda: date(2100, 1, 1)):
            rows = swaption_vol_udf.SwaptionVolRows([["1Yx10Y", "R", 50.0, 120.0], ["1Mx1Y", "R", "", 3.0]],
                                                    "Continuous", self.T0)
            n = convert.underlying(self.T0, "1Yx10Y").days
            self.assertAlmostEqual(rows[0][2], convert.vol_from_stdev(50.0, n), places=12)
            self.assertEqual(rows[1], ["1Mx1Y", "R", "", 3.0])
            with self.assertRaisesRegex(ValueError, "停止"):
                swaption_vol_udf.SwaptionVolRows([["フィードが停止しています"]], "Continuous", self.T0)

    def test_itm_buy_write_table_only_itmbw_rows(self):
        rows = bo_udf.ItmBuyWriteTable(
            ["ITMBW", "Fwd +sen", "ITMBW"], [99.95, 99.95, 100.1], [100.0, 100.0, 100.0], [3.0, 3.0, 3.0],
            [20 / 252] * 3,
        )
        self.assertEqual(rows[0], [bo_udf.ItmBuyWriteStrike(99.95, 100.0, 3.0, 20 / 252), ""])
        self.assertEqual(rows[1], ["", ""])
        self.assertEqual(rows[2][0], "")  # キャリーが負 → その行だけエラー
        self.assertIn("ITMBW", rows[2][1])

    def test_range_forward_table(self):
        t = 63 / 252
        rows = bo_udf.RangeForwardTable(
            ["JB380", "", "JB380", "JB380"], ["Call", "Put", "Put", ""], [99.5, 100.9, 100.9, 99.5],
            [100.2, 100.2, 100.2, 100.2], [3.0] * 4, [3.3] * 4, [t] * 4, ["", "", 0.05, ""],
        )
        self.assertEqual(rows[0], [pricer.range_forward_strike("Call", 99.5, 100.2, 3.0, 3.3, t), ""])
        self.assertEqual(rows[1], ["", ""])  # 銘柄が空欄の行
        self.assertEqual(rows[2], [pricer.range_forward_strike("Put", 100.9, 100.2, 3.0, 3.3, t, 0.05), ""])
        self.assertEqual(rows[3][0], "")  # 解く脚が空欄 → その行だけエラー
        self.assertIn("Call/Put", rows[3][1])

    def test_premium_table(self):
        rows = bo_udf.PremiumTable(
            ["Put", "", "Call"], [100.0, "", 100.0], [99.9, "", None], [3.0, "", 3.0], [20 / 252, "", 20 / 252],
        )
        self.assertEqual(rows[0], [bo_udf.BlackPremium("Put", 100.0, 99.9, 3.0, 20 / 252), ""])
        self.assertEqual(rows[1], ["", ""])
        self.assertEqual(rows[2][0], "")
        self.assertIn("ストライクが空です", rows[2][1])

    def test_greeks_table(self):
        rows = bo_udf.GreeksTable(
            ["Put", "", "Call"], [100.0, "", 100.0], [99.9, "", None], [3.0, "", 3.0], [20 / 252, "", 20 / 252],
        )
        g = pricer.black_greeks("Put", 100.0, 99.9, 3.0, 20 / 252)
        self.assertEqual(rows[0], [g.delta, g.gamma, g.vega, g.theta, ""])
        self.assertAlmostEqual(g.premium, bo_udf.BlackPremium("Put", 100.0, 99.9, 3.0, 20 / 252), places=12)
        self.assertEqual(rows[1], [""] * 5)
        self.assertEqual(rows[2][:4], [""] * 4)
        self.assertIn("ストライクが空です", rows[2][4])


@unittest.skipUnless(SAMPLES.exists(), "ユーザーのサンプル(data/bond_option_samples.toml)はローカルにだけある")
class UserSamplesTest(unittest.TestCase):
    """ユーザーのプライサー(正)との照合。入力からプレミアムまで通しで計算する。"""

    SWAP_VOLS = {"JN487_put_1M": 1.72121, "JB380_call_6M_repo20": 3.409683}  # JN487は画面の値からの逆算

    def test_samples(self):
        data = tomllib.loads(SAMPLES.read_text(encoding="utf-8"))
        bonds = {b["code"]: Jgb(b["coupon"], b["maturity"]) for b in data["bond"]}
        for s in data["sample"]:
            with self.subTest(s["id"]):
                b, t0, te = bonds[s["bond"]], s["trade_date"], s["expiry"]
                s0, se = settlement_date(t0, 1), settlement_date(te, s["exercise_settle_lag"])
                atm = s["atm_simple_yield"]
                spot = price_from_simple_yield(b, atm, s0)
                self.assertEqual(spot, s["atm_price"])
                fwd = pricer.forward_price(b, spot, s0, se, s["repo"])
                self.assertAlmostEqual(fwd.clean, s["bs_fwd_price"], delta=0.0005)
                if "premium" not in s:
                    continue
                # ストライクは se 起点(客先の値が正、test_customer_forward_quotes)。プライサーの bs_strike は te 起点で
                # se起点の値と合わない(ユーザーが後日検証するので残す)。プレミアムの照合にはプライサーのKをそのまま使う。
                strike = s["bs_strike"]
                md = pricer.forward_duration(b, fwd.dirty, se).modified_duration
                swap_vol = s.get("swap_vol", self.SWAP_VOLS.get(s["id"]))
                price_vol = swap_vol * math.sqrt(252) * md / 100
                self.assertAlmostEqual(price_vol, s["bs_price_vol"], delta=2e-5)
                premium = pricer.black_premium(s["type"], fwd.clean, strike, price_vol, option_term(t0, te))
                self.assertEqual(round(premium * 100, 4), s["premium"])

    def test_customer_forward_quotes(self):
        """客先の先渡の単利⇔単価(正)。受渡日 = エンドのT+1営業日を起点に換算する(ストライクと同じ規則)。"""
        data = tomllib.loads(SAMPLES.read_text(encoding="utf-8"))
        bonds = {b["code"]: Jgb(b["coupon"], b["maturity"]) for b in data["bond"]}
        for q in data["forward_quote"]:
            b, se = bonds[q["bond"]], settlement_date(q["end"], q["settle_lag"])
            for y, price in q["quotes"]:
                with self.subTest(end=q["end"], y=y):
                    self.assertEqual(price_from_simple_yield(b, y, se), price)
                    self.assertEqual(simple_yield_from_price(b, price, se), y)


if __name__ == "__main__":
    unittest.main()
