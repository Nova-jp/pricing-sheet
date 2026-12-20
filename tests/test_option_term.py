"""
オプションの満期までの時間(engine/common/option/term.py)のテスト。
スワップションのvolの換算・現物オプションのT・ボラの格子の補間が同じ数え方を使うことも確かめる。
"""

import math
import sys
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common.option import term  # noqa: E402
from engine.common.option.bond import pricer, vol  # noqa: E402
from engine.common.option.swaption import convert  # noqa: E402

T0 = date(2026, 10, 23)  # 金曜


class TermTest(unittest.TestCase):
    def test_business_days_count_today_and_not_the_expiry_day(self):
        self.assertEqual(term.business_days(T0, date(2026, 10, 26)), 1)  # 金曜の当日だけ
        self.assertEqual(term.business_days(T0, date(2026, 11, 24)), 20)  # 11/3・11/23の祝日を除く

    def test_option_term_is_business_days_over_252(self):
        self.assertEqual(term.option_term(T0, date(2026, 11, 24)), 20 / 252)

    def test_expiry_day_is_zero_and_past_expiry_is_rejected(self):
        self.assertEqual(term.option_term(T0, T0), 0)  # 満期日の当日(引け)は T = 0
        with self.assertRaisesRegex(ValueError, "過ぎています"):
            term.option_term(T0, date(2026, 10, 22))

    def test_holiday_date_counts_from_the_previous_close(self):
        # 日付で数えるとき、休日は直前の営業日の引け(10/24(土)・10/25(日) = 10/23(金))。月曜満期でも0日にしない
        fri, mon = date(2026, 10, 23), date(2026, 10, 26)
        for d in (date(2026, 10, 24), date(2026, 10, 25)):
            self.assertEqual(term.remaining_days(d, mon), term.remaining_days(fri, mon))
        self.assertEqual(term.remaining_days(date(2026, 10, 24), mon), 1)

    def test_one_day_is_one_business_day_in_years(self):
        self.assertEqual(term.ONE_DAY, 1 / term.TRADING_DAYS)
        self.assertEqual(term.TRADING_DAYS, 252)


class SharedCountTest(unittest.TestCase):
    """volを割った日数とTの日数が同じ関数から来る(ずれるとプレミアムを再現できない)。"""

    def test_swaption_contract_uses_the_same_count(self):
        u = convert.underlying(T0, "1Mx10Y")
        self.assertEqual(u.days, term.business_days(T0, u.expiry))
        self.assertEqual(term.option_term(T0, u.expiry), u.days / 252)

    def test_modules_share_the_same_objects(self):
        self.assertIs(convert.business_days, term.business_days)
        self.assertIs(vol.remaining_days, term.remaining_days)
        self.assertIs(convert.TRADING_DAYS, term.TRADING_DAYS)

    def test_theta_is_one_business_day(self):
        t = term.option_term(T0, date(2026, 11, 24))
        g = pricer.black_greeks("Call", 100.0, 100.0, 4.0, t)
        later = pricer.black_premium("Call", 100.0, 100.0, 4.0, t - term.ONE_DAY)
        self.assertAlmostEqual(g.theta, later - g.premium, places=12)


def at(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm))


THU, FRI, MON = date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 24)  # 11/23(月)は勤労感謝の日
EXPIRY = date(2026, 12, 21)  # 月曜


class IntradayTest(unittest.TestCase):
    """満期日の15時に0。1営業日をイブニング(15:30〜翌6:00)1 : 日中(8:45〜15:00)2 で減らす(option_time.toml)。"""

    def setUp(self):
        self._previous = term.set_config(term.TimeConfig())
        self.addCleanup(term.set_config, self._previous)
        self.n = term.business_days(FRI, EXPIRY)  # 金曜の引け時点

    def test_close_equals_the_date_count(self):
        self.assertEqual(term.remaining_days(at(FRI, 15), EXPIRY), self.n)
        self.assertEqual(term.remaining_days(FRI, EXPIRY), self.n)

    def test_day_session_decreases_linearly(self):
        self.assertAlmostEqual(term.remaining_days(at(FRI, 8, 45), EXPIRY), self.n + 2 / 3, places=12)
        # 8:45〜15:00の真ん中(11:52:30)で日中の半分(1/3日)が減る
        mid = datetime.combine(FRI, time(11, 52, 30))
        self.assertAlmostEqual(term.remaining_days(mid, EXPIRY), self.n + 1 / 3, places=12)

    def test_evening_decreases_linearly_and_gaps_are_flat(self):
        # 木曜の15時過ぎ〜15:30は止まる(金曜の1営業日が丸々残る)
        self.assertAlmostEqual(term.remaining_days(at(THU, 15, 1), EXPIRY), self.n + 1, places=12)
        self.assertAlmostEqual(term.remaining_days(at(THU, 15, 30), EXPIRY), self.n + 1, places=12)
        # 15:30〜翌6:00(14.5時間)の真ん中の22:45でイブニングの半分(1/6日)が減る
        self.assertAlmostEqual(term.remaining_days(at(THU, 22, 45), EXPIRY), self.n + 5 / 6, places=12)
        # 6:00〜8:45は止まる
        self.assertAlmostEqual(term.remaining_days(at(FRI, 6), EXPIRY), self.n + 2 / 3, places=12)
        self.assertAlmostEqual(term.remaining_days(at(FRI, 7), EXPIRY), self.n + 2 / 3, places=12)

    def test_continuous_across_the_close(self):
        before = term.remaining_days(datetime.combine(FRI, time(14, 59, 59)), EXPIRY)
        after = term.remaining_days(datetime.combine(FRI, time(15, 0, 1)), EXPIRY)
        self.assertAlmostEqual(before, self.n, delta=1e-4)
        self.assertAlmostEqual(after, self.n, places=12)

    def test_weekend_and_holiday_only_the_friday_evening_decreases(self):
        # 金曜の夜〜土曜の朝がイブニング。その後は火曜(月曜は祝日)の8:45まで減らない
        self.assertAlmostEqual(term.remaining_days(at(date(2026, 11, 21), 12), EXPIRY), self.n - 1 + 2 / 3, places=12)
        self.assertAlmostEqual(term.remaining_days(at(date(2026, 11, 23), 20), EXPIRY), self.n - 1 + 2 / 3, places=12)
        self.assertAlmostEqual(term.remaining_days(at(MON, 15), EXPIRY), self.n - 1, places=12)

    def test_expiry_day(self):
        self.assertAlmostEqual(term.remaining_days(at(EXPIRY, 8, 45), EXPIRY), 2 / 3, places=12)
        self.assertAlmostEqual(term.option_term(at(EXPIRY, 8, 45), EXPIRY), 2 / 3 / 252, places=15)
        self.assertEqual(term.remaining_days(at(EXPIRY, 15), EXPIRY), 0)
        # 満期日の15時(日付なら引け)は T = 0(本源的価値で評価する。エラーにしない)
        for when in (at(EXPIRY, 15), at(EXPIRY, 15, 30), EXPIRY):
            self.assertEqual(term.option_term(when, EXPIRY), 0)
        # 夜間取引に入った後・翌日は満期を過ぎている
        next_day = date.fromordinal(EXPIRY.toordinal() + 1)
        for when in (at(EXPIRY, 16), next_day):
            with self.assertRaisesRegex(ValueError, "過ぎています"):
                term.option_term(when, EXPIRY)

    def test_daily_method_ignores_the_time(self):
        term.set_config(term.TimeConfig(method=term.DAILY))
        self.assertEqual(term.remaining_days(at(FRI, 8, 45), EXPIRY), self.n)

    def test_calendar_days(self):
        self.assertEqual(term.calendar_days(FRI, EXPIRY), (EXPIRY - FRI).days)
        self.assertAlmostEqual(term.calendar_days(at(FRI, 9), EXPIRY), (EXPIRY - FRI).days + 0.25, places=12)

    def test_swaption_vol_divides_the_same_stdev_by_the_remaining_days(self):
        u = convert.underlying(FRI, "1Mx10Y")
        close = term.remaining_days(FRI, u.expiry)
        morning = term.remaining_days(at(FRI, 8, 45), u.expiry)
        self.assertAlmostEqual(convert.vol_from_stdev(10.0, morning) / convert.vol_from_stdev(10.0, close),
                               math.sqrt(close / morning), places=12)


class DailyModeTest(unittest.TestCase):
    """Daily: 今日の翌営業日から満期日までの営業日数(今日は含めず満期日は含める)。時刻は見ず、満期日の当日は0。"""

    EXPIRY = date(2026, 12, 30)  # JBF7(2027年1月限)の取引最終日。12/31〜1/3は休日

    def setUp(self):
        # Continuous の設定(option_time.toml)に左右されないことも確かめるため、時間帯の方式にしておく
        self._previous = term.set_config(term.TimeConfig())
        self.addCleanup(term.set_config, self._previous)

    def days(self, when):
        return term.remaining_days(when, self.EXPIRY, mode=term.DAILY_MODE)

    def test_counts_from_the_next_business_day_to_the_expiry_day(self):
        self.assertEqual(self.days(date(2026, 12, 16)), 10)  # 12/17〜12/30の営業日
        self.assertEqual(self.days(date(2026, 12, 29)), 1)  # 満期日の前営業日は1
        self.assertEqual(self.days(self.EXPIRY), 0)  # 満期日の当日は0
        self.assertLess(self.days(date(2027, 1, 4)), 0)  # 過ぎたら負

    def test_one_day_option(self):
        # 12/21(月)に取引した12/22(火)満期は1日(12/22の15時に満期)
        self.assertEqual(term.remaining_days(date(2026, 12, 21), date(2026, 12, 22), mode=term.DAILY_MODE), 1)

    def test_is_the_close_count_on_business_days(self):
        for d in (date(2026, 12, 16), date(2026, 12, 25), date(2026, 12, 29), self.EXPIRY):
            self.assertEqual(self.days(d), term.business_days(d, self.EXPIRY))

    def test_ignores_the_time_and_steps_at_midnight(self):
        for t in (datetime(2026, 12, 16, 0, 1), datetime(2026, 12, 16, 9), datetime(2026, 12, 16, 15),
                  datetime(2026, 12, 16, 23, 59)):
            self.assertEqual(self.days(t), 10)
        self.assertEqual(self.days(datetime(2026, 12, 17, 0, 1)), 9)

    def test_holidays_do_not_count_down(self):
        # 営業日ベース(252日)なので、休日の間は減らない: 土曜・日曜 = 金曜、月曜の0時に1日減る
        self.assertEqual(self.days(date(2026, 12, 19)), self.days(date(2026, 12, 18)))
        self.assertEqual(self.days(date(2026, 12, 20)), self.days(date(2026, 12, 18)))
        self.assertEqual(self.days(date(2026, 12, 21)), self.days(date(2026, 12, 18)) - 1)

    def test_option_term_and_calendar_days(self):
        self.assertEqual(term.option_term(date(2026, 12, 16), self.EXPIRY, mode=term.DAILY_MODE), 10 / 252)
        self.assertEqual(term.option_term(self.EXPIRY, self.EXPIRY, mode=term.DAILY_MODE), 0)  # 当日は T = 0
        with self.assertRaisesRegex(ValueError, "過ぎています"):
            term.option_term(date(2026, 12, 31), self.EXPIRY, mode=term.DAILY_MODE)
        self.assertEqual(term.calendar_days(date(2026, 12, 16), self.EXPIRY, mode=term.DAILY_MODE), 14)
        self.assertEqual(term.calendar_days(datetime(2026, 12, 29, 14), self.EXPIRY, mode=term.DAILY_MODE), 1)
        # 暦日数は休日も減る
        self.assertEqual(term.calendar_days(date(2026, 12, 19), self.EXPIRY, mode=term.DAILY_MODE), 11)

    def test_continuous_is_the_default_and_unchanged(self):
        d = date(2026, 12, 16)
        self.assertEqual(term.remaining_days(d, self.EXPIRY), term.business_days(d, self.EXPIRY))
        self.assertEqual(term.remaining_days(d, self.EXPIRY, mode="Continuous"), 10)
        now = datetime(2026, 12, 16, 11)
        self.assertEqual(term.remaining_days(now, self.EXPIRY, mode=term.CONTINUOUS_MODE),
                         term.remaining_days(now, self.EXPIRY))

    def test_parse_mode(self):
        self.assertEqual(term.parse_mode(" daily "), term.DAILY_MODE)
        self.assertEqual(term.parse_mode("CONTINUOUS"), term.CONTINUOUS_MODE)
        for bad in ("", None, "session", "Step"):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "TimeDecay"):
                term.parse_mode(bad)
        with self.assertRaises(ValueError):
            term.remaining_days(date(2026, 12, 16), self.EXPIRY, mode="daily-step")


class StdevTest(unittest.TestCase):
    """σ√T はプレミアムだけで決まる。どの数え方のvolからでも同じ σ√T に戻り、別の数え方の日数で割り直せる。"""

    def test_round_trip(self):
        for days in (0.4, 1.0, 10.0, 11.0, 250.0):
            vol = convert.vol_from_stdev(12.5, days)
            self.assertAlmostEqual(convert.stdev_from_vol(vol, days), 12.5, places=12)
        with self.assertRaises(ValueError):
            convert.stdev_from_vol(50.0, 0.0)

    def test_db_vol_rescaled_to_the_daily_mode(self):
        # 朝バッチのvol(引け時点の日数で割った値)→ σ√T → Daily の日数で割ったvol。σ√T は変わらない
        d, expiry = date(2026, 12, 16), date(2026, 12, 30)
        close, daily = term.remaining_days(d, expiry), term.remaining_days(d, expiry, mode=term.DAILY_MODE)
        db_vol = convert.vol_from_stdev(8.0, close)
        daily_vol = convert.vol_from_stdev(convert.stdev_from_vol(db_vol, close), daily)
        self.assertAlmostEqual(daily_vol, db_vol * math.sqrt(close / daily), places=12)
        self.assertAlmostEqual(daily_vol * math.sqrt(daily / term.TRADING_DAYS), 8.0, places=12)


class ConfigFileTest(unittest.TestCase):
    def _load(self, text: str) -> term.TimeConfig:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "option_time.toml"
            path.write_text(text, encoding="utf-8")
            return term.load_config(path)

    def test_repository_file_is_the_decided_default(self):
        self.assertEqual(term.load_config(), term.TimeConfig())

    def test_missing_file_is_the_default(self):
        self.assertEqual(term.load_config(Path(tempfile.gettempdir()) / "no_such_option_time.toml"), term.TimeConfig())

    def test_custom_sessions(self):
        cfg = self._load('expiry_time = "15:00"\nmethod = "session"\n'
                         '[[session]]\nname = "day"\nstart = "09:00"\nend = "15:00"\nweight = 1\n')
        self.assertEqual(cfg.sessions, (term.Session("day", time(9), time(15), 1.0),))
        self.assertAlmostEqual(term.remaining_fraction(at(FRI, 12), cfg), 0.5, places=12)

    def test_bad_files_are_rejected(self):
        for text, message in [
            ('method = "hourly"\n', "method"),
            ('foo = 1\n', "知らない項目"),
            ('[[session]]\nstart = "08:45"\nend = "15:00"\nweight = 0\n', "weight"),
            ('[[session]]\nstart = "08:45"\nend = "16:00"\nweight = 1\n', "はみ出し"),
            ('[[session]]\nstart = "08:45"\nend = "15:00"\nweight = 1\n'
             '[[session]]\nstart = "12:00"\nend = "13:00"\nweight = 1\n', "重なって"),
            ('[[session]]\nstart = "8時"\nend = "15:00"\nweight = 1\n', "HH:MM"),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                self._load(text)


if __name__ == "__main__":
    unittest.main()
