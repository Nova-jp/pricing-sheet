"""
BondOption.xlsm のFutOptシート(国債先物オプションの板。engine/bond_option/futures_options.py と udf.py の FutOpt*)の
テスト: 限月の規則、気配 → 価格ボラ、残りの営業日数、CTDを決めるレポの推定(TONA)、CTD(前日の引け)。

実行方法:
    python -m unittest tests.test_bond_option_futopt -v
"""

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.bond_option import futures_options, udf  # noqa: E402
from engine.common import bond, futures_ctd, jgb_futures, udf_common  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.common.option import term  # noqa: E402
from engine.common.option.bond import pricer  # noqa: E402

T0 = date(2026, 10, 23)  # 金曜
BASE = date(2026, 10, 22)  # 前の営業日(DBの最後の引け)
FUT = 128.10
REPO = 0.5


class ContractAndVolTest(unittest.TestCase):
    def test_contract(self):
        """限月 → 原資産の先物のRIC・取引最終日・先物の受渡日(1・2月限は3月限)。"""
        self.assertEqual(udf.FutOptContract(date(2027, 1, 15)),
                         [["JGBH7"], [date(2026, 12, 30)], [jgb_futures.delivery_date(jgb_futures.Contract(2027, 3))]])
        self.assertEqual(udf.FutOptContract(date(2026, 12, 1)),
                         [["JGBZ6"], [date(2026, 11, 30)], [date(2026, 12, 21)]])
        with self.assertRaisesRegex(ValueError, "限月"):
            udf.FutOptContract("")

    def test_bus_days_today_only(self):
        """残りの営業日数は今の時刻で数え、取引日は今日だけ(空欄・過去日・未来日はエラー)。"""
        expiry = date(2026, 11, 30)
        with mock.patch.object(udf_common, "_today", return_value=T0), \
                mock.patch.object(udf_common, "_now", return_value=datetime(2026, 10, 23, 15, 0)):
            self.assertEqual(udf.FutOptBusDays(expiry, T0), term.remaining_days(datetime(2026, 10, 23, 15, 0), expiry))
            with self.assertRaisesRegex(ValueError, "空欄"):
                udf.FutOptBusDays(expiry, "")
            with self.assertRaisesRegex(ValueError, "今日にしてください"):
                udf.FutOptBusDays(expiry, date(2026, 10, 22))
            with self.assertRaisesRegex(ValueError, "未来日"):
                udf.FutOptBusDays(expiry, date(2026, 10, 26))

    def test_vol(self):
        """気配 → 価格ボラ。ボラは気配を再現し、気配が無い・本質的価値以下・ストライクが空欄は空欄。"""
        days = 25.0
        t = days / 252
        rows = udf.FutOptVol("Call", 128.08, [128.0, 128.5, "", 120.0], [0.40, "", 0.1, 8.0], [0.45, 0.30, 0.2, 8.5],
                             days)
        self.assertAlmostEqual(pricer.black_premium("Call", 128.08, 128.0, rows[0][0], t), 0.40, places=9)
        self.assertAlmostEqual(pricer.black_premium("Call", 128.08, 128.0, rows[0][1], t), 0.45, places=9)
        self.assertLess(rows[0][0], rows[0][1])
        self.assertEqual(rows[1][0], "")  # Bidが無い
        self.assertIsInstance(rows[1][1], float)
        self.assertEqual(rows[2], ["", ""])  # ストライクが空欄
        self.assertEqual(rows[3][0], "")  # 本質的価値 8.08 以下
        self.assertIsInstance(rows[3][1], float)
        put = udf.FutOptVol("Put", 128.08, [128.0], [0.30], [0.35], days)
        self.assertAlmostEqual(pricer.black_premium("Put", 128.08, 128.0, put[0][0], t), 0.30, places=9)
        with self.assertRaisesRegex(ValueError, "先物の値"):
            udf.FutOptVol("Call", "", [128.0], [0.4], [0.45], days)
        with self.assertRaisesRegex(ValueError, "残りの営業日数"):
            udf.FutOptVol("Call", 128.08, [128.0], [0.4], [0.45], 0)
        with self.assertRaisesRegex(ValueError, "行数"):
            futures_options.vol_rows("Call", 128.0, [128.0], [0.4], [], t)

    def test_risk_from_expiry(self):
        """FutOptRisk: 利回りは先物の受渡日起点の先渡複利、DD・MD・CXはその利回りのまま取引最終日の翌営業日起点。"""
        coupon, maturity = 0.8, date(2034, 3, 20)
        jgb = pricer.Jgb(coupon, maturity)
        delivery, risk_start = date(2027, 3, 23), date(2027, 1, 4)
        dirty = 125.72 * 0.706302 + bond.accrued_interest(jgb, delivery)
        y, dd, md, cx = udf.FutOptRisk(coupon, maturity, dirty, delivery, risk_start)[0]
        at_delivery = pricer.forward_duration(jgb, dirty, delivery)
        self.assertEqual(y, at_delivery.compound_yield)  # 利回りは受渡日起点のまま
        self.assertAlmostEqual(dd, pricer.dollar_duration(jgb, y, risk_start), places=12)
        self.assertAlmostEqual(md, dd / pricer.dirty_price(jgb, y, risk_start) * 100, places=12)
        self.assertAlmostEqual(cx, pricer.dollar_convexity(jgb, y, risk_start), places=12)
        self.assertGreater(dd, at_delivery.dollar_duration)  # 起点が早いぶん長い
        # 起点を受渡日にすれば利回り・DD・CXは現物オプションと同じ forward_duration(MDの分母は切り捨てた利回りでの単価)
        same = udf.FutOptRisk(coupon, maturity, dirty, delivery, delivery)[0]
        self.assertEqual([same[0], same[1], same[3]],
                         [at_delivery.compound_yield, at_delivery.dollar_duration, at_delivery.dollar_convexity])
        self.assertAlmostEqual(same[2], at_delivery.modified_duration, places=3)
        with self.assertRaisesRegex(ValueError, "リスクの起点"):
            udf.FutOptRisk(coupon, maturity, dirty, delivery, "")


class RepoAndCtdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        self.store.save_jgb_bonds([
            JgbRecord("JB375", "JP03750067=", "XX1", 1.1, date(2034, 6, 20)),
            JgbRecord("JB380", "JP03800067=", "XX2", 1.7, date(2035, 9, 20)),
            JgbRecord("JB360", "JP03600067=", "XX3", 0.1, date(2030, 9, 20)),  # 残存が短く受渡適格でない
        ])
        self.store.save_jgb_closes([
            JgbClose(BASE, "JB375", 1.55), JgbClose(BASE, "JB380", 1.70), JgbClose(BASE, "JB360", 1.0),
            JgbClose(T0, "JB375", 1.60), JgbClose(T0, "JB380", 1.75),  # 取引日の値は使わない
        ])
        self.store.save_fut_settles([(BASE - timedelta(days=1), "2026-12", 127.5), (BASE, "2026-12", FUT),
                                     (T0, "2026-12", 120.0)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_tona_repo(self):
        """段は水準の変わり目だけで変わり、取引日の前日までの実績の、最後の日の段の値。"""
        d0 = date(2026, 9, 1)
        fixings = {d0 + timedelta(days=i): (0.477 if i < 20 else 0.727) + (0.001 if i % 2 else 0.0)
                   for i in range(40)}
        r = futures_ctd.tona_repo(fixings, d0 + timedelta(days=39))
        self.assertEqual(r.step_start, d0 + timedelta(days=20))
        self.assertAlmostEqual(r.rate, jgb_futures.repo_on(jgb_futures.repo_steps(fixings), r.as_of))
        self.assertEqual(futures_ctd.tona_repo(fixings, d0 + timedelta(days=10)).rate, 0.477)  # 利上げ前
        with self.assertRaisesRegex(ValueError, "TONA"):
            futures_ctd.tona_repo(fixings, d0 - timedelta(days=1))
        with mock.patch.object(udf_common, "_db_fixings", return_value=fixings), \
                mock.patch.object(udf_common, "_today", return_value=d0 + timedelta(days=60)):
            out = udf.FutOptRepo(d0 + timedelta(days=40))  # 前日までの実績
        self.assertEqual(out, [[r.rate], [r.step_start], [r.as_of]])

    def test_ctd_uses_previous_close(self):
        """CTD = 取引日より前で直近の清算値の日の、受渡適格銘柄のネットベーシス最小(PositionSheetと同じ)。"""
        with self.store:
            c = futures_options.ctd(self.store, "JGBZ6", T0, REPO)
            ref = futures_ctd.ctd_row(self.store, jgb_futures.Contract(2026, 12), FUT, BASE, REPO)
        self.assertEqual((c.base_date, c.settle), (BASE, FUT))
        self.assertEqual((c.code, c.coupon, c.maturity, c.conversion_factor),
                         (ref.code, ref.coupon, ref.maturity, ref.conversion_factor))
        self.assertIn(c.code, ("JB375", "JB380"))
        with mock.patch.object(udf_common, "_historical_store", lambda: self.store), \
                mock.patch.object(udf_common, "_today", return_value=T0):
            out = udf.FutOptCtd("JGBZ6", REPO, T0)
            self.assertEqual(out, [[BASE], [FUT], [c.code], [c.coupon], [c.maturity], [c.conversion_factor]])
            self.assertEqual(udf.FutOptCtd("2026-12", REPO, T0), out)  # 限月の表記でもよい
            with self.assertRaisesRegex(ValueError, "Repo"):
                udf.FutOptCtd("JGBZ6", "", T0)
            with self.assertRaisesRegex(ValueError, "清算値"):
                udf.FutOptCtd("JGBH7", REPO, T0)

    def test_ctd_needs_closes_on_base_date(self):
        self.store.save_fut_settles([(date(2026, 10, 21), "2027-03", 127.0)])
        with self.store, self.assertRaisesRegex(ValueError, "引け値"):
            futures_options.ctd(self.store, "JGBH7", T0, REPO)


if __name__ == "__main__":
    unittest.main()
