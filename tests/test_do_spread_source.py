"""
DO spread(TraditionのDTIBOR vs TONA)の引けの取り方(engine/common/do_spread_source.py)のテスト。LSEGには接続しない。
- RICの表記・Positionのピラー→テナー(1年未満と、Traditionに無いテナーは無し)
- 15:00 JST以前の最後のミッド(BID・ASKは片方だけのティックを持ち越す。ティックの無い日は前の値を持ち越す)
"""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.common import do_spread_source as s  # noqa: E402

JST = s.JST
UTC = timezone.utc


def _jst(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=JST)


class RicTest(unittest.TestCase):
    def test_ric(self):
        self.assertEqual(s.ric("6M", "10Y"), "JPYSB6DTO10YS=TRDT")
        self.assertEqual(s.ric("1m", "18M"), "JPYSB1DTO18MS=TRDT")

    def test_tenor_of_pillar(self):
        self.assertEqual(s.tenor_of_pillar("12M"), "1Y")
        self.assertEqual(s.tenor_of_pillar("18M"), "18M")
        self.assertEqual(s.tenor_of_pillar("24M"), "2Y")
        self.assertEqual(s.tenor_of_pillar(" 36m "), "3Y")
        self.assertEqual(s.tenor_of_pillar("40Y"), "40Y")
        for p in ("6M", "11M", "O/N", "1W", "15M", "21M", "13Y", ""):
            self.assertIsNone(s.tenor_of_pillar(p), p)  # 1年未満は補わない・Traditionに無いテナー


class ClosesFromTicksTest(unittest.TestCase):
    def test_last_mid_at_or_before_15h_jst(self):
        ticks = [
            (_jst(2026, 11, 26, 9, 0), 50.0, 60.0),
            (_jst(2026, 11, 26, 15, 0), 51.0, None),  # 15:00ちょうどは入れる。ASKは前の値を持ち越す
            (_jst(2026, 11, 26, 15, 1), 70.0, 80.0),  # 15時より後は翌日の持ち越しにだけ使う
            (_jst(2026, 11, 27, 14, 0).astimezone(UTC), 52.0, 62.0),  # UTCの時刻でもJSTで判定する
        ]
        out = s.closes_from_ticks(ticks, date(2026, 11, 25), date(2026, 11, 30))
        self.assertEqual(out, {
            date(2026, 11, 26): 55.5,
            date(2026, 11, 27): 57.0,
            date(2026, 11, 30): 57.0,  # 土日は入れず、ティックの無い月曜は前の値を持ち越す
        })  # 11/25は前に値が無いので入れない

    def test_carry_in_from_before_start(self):
        ticks = [(_jst(2026, 11, 20, 10, 0), 40.0, 50.0)]
        out = s.closes_from_ticks(ticks, date(2026, 11, 24), date(2026, 11, 24))
        self.assertEqual(out, {date(2026, 11, 24): 45.0})

    def test_bid_only_until_ask_arrives(self):
        ticks = [(_jst(2026, 11, 26, 9, 0), 50.0, None), (_jst(2026, 11, 27, 9, 0), None, 60.0)]
        out = s.closes_from_ticks(ticks, date(2026, 11, 26), date(2026, 11, 27))
        self.assertEqual(out, {date(2026, 11, 27): 55.0})


if __name__ == "__main__":
    unittest.main()
