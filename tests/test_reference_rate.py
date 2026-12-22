"""
ASWのリファレンス(engine/common/reference_rate.py)のテスト。

- 候補は1Y以上の期間のテナー(12M → 1Y、15M等も含む)。O/N・週物・1年未満・会合スワップは使わない
- スポット日+期間(日本のカレンダー、Modified Following)が償還日に一番近いテナー、同じ差なら短いほう
- for_curves はカーブに使ったテナー(採否フラグ≠0)だけを候補にし、レートはそのクォートのまま

実行方法:
    python -m unittest tests.test_reference_rate -v
"""

import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common import market, reference_rate, udf_common  # noqa: E402
from tests.test_market_risk import _rt_range  # noqa: E402

SPOT = date(2026, 9, 29)  # 火曜
QUOTES = {"O/N": 0.48, "1W": 0.49, "6M": 0.6, "12M": 0.8, "15M": 0.85, "24M": 0.9, "5Y": 1.2, "10Y": 1.6,
          "M1": 0.75, "RD": 0.5}


class NearestTest(unittest.TestCase):
    def _near(self, maturity, quotes=QUOTES):
        return reference_rate.nearest(SPOT, quotes, maturity)

    def test_nearest_by_end_date(self):
        self.assertEqual(self._near(date(2035, 9, 20)), reference_rate.ReferenceRate("10Y", 1.6, date(2036, 9, 29)))
        self.assertEqual(self._near(date(2031, 3, 20)).tenor, "5Y")
        self.assertEqual(self._near(date(2045, 3, 20)).tenor, "10Y")  # 一番長い年限より長い銘柄

    def test_short_bond_uses_one_year_and_month_tenors(self):
        self.assertEqual(self._near(date(2027, 3, 20)), reference_rate.ReferenceRate("1Y", 0.8, date(2027, 9, 29)))
        self.assertEqual(self._near(date(2028, 1, 20)).tenor, "15M")  # 15M(2027-12-29)が一番近い
        self.assertEqual(self._near(date(2028, 6, 20)).tenor, "2Y")  # 24M → 2Y

    def test_tie_takes_shorter(self):
        # 1Y(2027-09-29)と2Y(2028-09-29)のちょうど真ん中
        quotes = {"1Y": 0.8, "2Y": 0.9}
        mid = date(2027, 9, 29) + (date(2028, 9, 29) - date(2027, 9, 29)) / 2
        self.assertEqual(self._near(mid, quotes).tenor, "1Y")

    def test_end_date_is_adjusted(self):
        # 2026-09-29 + 5Y = 2031-09-29(月)、+ 4Y = 2030-09-29(日)→ 2030-09-30
        self.assertEqual(self._near(date(2030, 9, 1), {"4Y": 1.0}).end, date(2030, 9, 30))

    def test_no_candidate(self):
        self.assertIsNone(self._near(date(2027, 3, 20), {"O/N": 0.48, "6M": 0.6, "M1": 0.75}))


class CloseRateTest(unittest.TestCase):
    def test_matches_db_labels(self):
        db = {"12M": 0.8, "24M": 0.9, "15M": 0.85, "10Y": 1.6, "M1": 0.75}
        self.assertEqual(reference_rate.close_rate("1Y", db), 0.8)
        self.assertEqual(reference_rate.close_rate("2Y", db), 0.9)
        self.assertEqual(reference_rate.close_rate("15M", db), 0.85)
        self.assertEqual(reference_rate.close_rate("10Y", db), 1.6)
        self.assertIsNone(reference_rate.close_rate("5Y", db))
        self.assertIsNone(reference_rate.close_rate("10Y", {}))


class ForCurvesTest(unittest.TestCase):
    def test_uses_only_tenors_in_curve(self):
        market._cache.clear()
        with mock.patch.object(udf_common, "_db_fixings", lambda: {}):
            curves = udf_common._market(_rt_range(flags={"10Y": 0}), date(2026, 9, 25))
        quotes = dict(curves.snapshot.quotes)
        ref = reference_rate.for_curves(curves, date(2036, 9, 20))
        self.assertNotEqual(ref.tenor, "10Y")  # フラグ0のテナーは使わない
        self.assertEqual(ref.rate, quotes[ref.tenor.lower()])
        self.assertEqual(
            ref, reference_rate.nearest(curves.spot_date, {k: v for k, v in quotes.items() if k != "10y"}, date(2036, 9, 20))
        )


if __name__ == "__main__":
    unittest.main()
