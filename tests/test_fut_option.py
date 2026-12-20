"""
FutOption.xlsm のFutOptシート(国債先物オプションの板。engine/fut_option/board.py と udf.py の FutOpt*)の
テスト: 限月の規則、気配 → 価格ボラ、残りの営業日数、CTDを決めるレポの推定(TONA)、CTD(前日の引け)。

実行方法:
    python -m unittest tests.test_fut_option -v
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

from engine.fut_option import board as futures_options, udf  # noqa: E402
from engine.common import bond, futures_ctd, jgb_futures, tick_source, udf_common  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.common.option import term  # noqa: E402
from engine.common.option.bond import pricer  # noqa: E402

T0 = date(2026, 10, 23)  # 金曜
BASE = date(2026, 10, 22)  # 前の営業日(DBの最後の引け)
FUT = 128.10
REPO = 0.5
# 2027年1月限(JGBH7)のCTDの例
COUPON, MATURITY = 0.8, date(2034, 3, 20)
DELIVERY, RISK_START, EXPIRY = date(2027, 3, 23), date(2027, 1, 4), date(2026, 12, 30)
DIRTY = 125.72 * 0.706302 + bond.accrued_interest(pricer.Jgb(COUPON, MATURITY), DELIVERY)


class ContractAndVolTest(unittest.TestCase):
    def test_contract(self):
        """限月 → 原資産の先物のRIC・取引最終日・先物の受渡日(1・2月限は3月限)。"""
        self.assertEqual(udf.FutOptContract(date(2027, 1, 15)),
                         [["JGBH7"], [date(2026, 12, 30)], [jgb_futures.delivery_date(jgb_futures.Contract(2027, 3))]])
        self.assertEqual(udf.FutOptContract(date(2026, 12, 1)),
                         [["JGBZ6"], [date(2026, 11, 30)], [date(2026, 12, 21)]])
        with self.assertRaisesRegex(ValueError, "限月"):
            udf.FutOptContract("")

    def test_vol_rows(self):
        """気配 → 価格ボラ。ボラは気配を再現し、気配が無い・本質的価値以下・ストライクが空欄は空欄。"""
        t = 25.0 / 252
        rows = futures_options.vol_rows("Call", 128.08, [128.0, 128.5, "", 120.0], [0.40, "", 0.1, 8.0],
                                        [0.45, 0.30, 0.2, 8.5], t)
        self.assertAlmostEqual(pricer.black_premium("Call", 128.08, 128.0, rows[0][0], t), 0.40, places=9)
        self.assertAlmostEqual(pricer.black_premium("Call", 128.08, 128.0, rows[0][1], t), 0.45, places=9)
        self.assertLess(rows[0][0], rows[0][1])
        self.assertIsNone(rows[1][0])  # Bidが無い
        self.assertIsInstance(rows[1][1], float)
        self.assertEqual(rows[2], [None, None])  # ストライクが空欄
        self.assertIsNone(rows[3][0])  # 本質的価値 8.08 以下
        with self.assertRaisesRegex(ValueError, "行数"):
            futures_options.vol_rows("Call", 128.0, [128.0], [0.4], [], t)
        with self.assertRaisesRegex(ValueError, "取引最終日"):
            futures_options.vol_rows("Call", 128.0, [128.0], [0.4], [0.5], -1 / 252)
        # 取引最終日の当日(t = 0)はエラーにせず、ボラは逆算できないので空欄
        self.assertEqual(futures_options.vol_rows("Call", 128.0, [128.0], [0.4], [0.5], 0), [[None, None]])

    def test_risk_from_expiry(self):
        """CTDのDD等: 利回りは先物の受渡日起点の先渡複利、DD・MD・CXはその利回りのまま取引最終日の翌営業日起点。"""
        jgb = pricer.Jgb(COUPON, MATURITY)
        dirty = DIRTY
        y, dd, md, cx = udf._risk(COUPON, MATURITY, dirty, DELIVERY, RISK_START)
        at_delivery = pricer.forward_duration(jgb, dirty, DELIVERY)
        self.assertEqual(y, at_delivery.compound_yield)  # 利回りは受渡日起点のまま
        self.assertAlmostEqual(dd, pricer.dollar_duration(jgb, y, RISK_START), places=12)
        self.assertAlmostEqual(md, dd / pricer.dirty_price(jgb, y, RISK_START) * 100, places=12)
        self.assertAlmostEqual(cx, pricer.dollar_convexity(jgb, y, RISK_START), places=12)
        self.assertGreater(dd, at_delivery.dollar_duration)  # 起点が早いぶん長い
        # 起点を受渡日にすれば利回り・DD・CXは現物オプションと同じ forward_duration(MDの分母は切り捨てた利回りでの単価)
        same = udf._risk(COUPON, MATURITY, dirty, DELIVERY, DELIVERY)
        self.assertEqual([same[0], same[1], same[3]],
                         [at_delivery.compound_yield, at_delivery.dollar_duration, at_delivery.dollar_convexity])
        self.assertAlmostEqual(same[2], at_delivery.modified_duration, places=3)
        with self.assertRaisesRegex(ValueError, "リスクの起点"):
            udf._risk(COUPON, MATURITY, dirty, DELIVERY, "")

    def test_board(self):
        """板1つを1回で: 行ごとのコール・プットの Bid・Askのボラと、1行目だけの [Bus days, Fwd yield, DD, MD, CX]。
        今の時刻で残りの期間を数え、取引日は今日だけ。"""
        now = datetime(2026, 12, 14, 10, 0)
        days = term.remaining_days(now, EXPIRY)
        t = days / term.TRADING_DAYS
        strikes = [128.0, 128.25, ""]
        cb = [pricer.black_premium("Call", 128.1, k, 2.8, t) if k else "" for k in strikes]
        pa = [pricer.black_premium("Put", 128.1, k, 3.0, t) if k else "" for k in strikes]
        with mock.patch.object(udf_common, "_today", return_value=now.date()), \
                mock.patch.object(udf_common, "_now", return_value=now):
            out = udf.FutOptBoard(128.1, strikes, cb, ["", 0.5, ""], [0.3, "", ""], pa, COUPON, MATURITY, DIRTY,
                                  DELIVERY, RISK_START, EXPIRY, "Continuous", now.date())
            self.assertEqual(len(out), 3)
            self.assertTrue(all(len(r) == 9 for r in out))
            self.assertAlmostEqual(out[0][0], 2.8, places=6)
            self.assertEqual(out[0][1], "")  # Askが無い
            self.assertAlmostEqual(out[1][3], 3.0, places=6)
            self.assertEqual(out[2][:4], ["", "", "", ""])  # ストライクが空欄
            risk = udf._risk(COUPON, MATURITY, DIRTY, DELIVERY, RISK_START)
            self.assertEqual(out[0][4:], [days, *risk])
            self.assertEqual(out[1][4:], [""] * 5)  # 板で1つの値は1行目だけ
            with self.assertRaisesRegex(ValueError, "今日にしてください"):
                udf.FutOptBoard(128.1, strikes, cb, cb, pa, pa, COUPON, MATURITY, DIRTY, DELIVERY, RISK_START,
                                EXPIRY, "Continuous", date(2026, 12, 11))
            with self.assertRaisesRegex(ValueError, "先物の値"):
                udf.FutOptBoard("", strikes, cb, cb, pa, pa, COUPON, MATURITY, DIRTY, DELIVERY, RISK_START,
                                EXPIRY, "Continuous", now.date())
        with mock.patch.object(udf_common, "_today", return_value=EXPIRY), \
                mock.patch.object(udf_common, "_now", return_value=datetime.combine(EXPIRY, datetime.min.time()) +
                                  timedelta(hours=16)), self.assertRaisesRegex(ValueError, "取引最終日"):
            udf.FutOptBoard(128.1, strikes, cb, cb, pa, pa, COUPON, MATURITY, DIRTY, DELIVERY, RISK_START, EXPIRY,
                            "Continuous", EXPIRY)


    def test_board_daily_mode(self):
        """TimeDecay = Daily: 残りは今日の翌営業日から取引最終日までの営業日数で、時刻で変わらない。空欄はエラー。
        取引最終日の当日は0(時間価値なし): ボラは空欄、DD等はそのまま出す。"""
        strikes, cb, pa = [128.0], [0.4], [0.3]
        args = (128.1, strikes, cb, cb, pa, pa, COUPON, MATURITY, DIRTY, DELIVERY, RISK_START, EXPIRY)
        outs = []
        for now in (datetime(2026, 12, 16, 9, 0), datetime(2026, 12, 16, 14, 59), datetime(2026, 12, 16, 20, 0)):
            with mock.patch.object(udf_common, "_today", return_value=now.date()), \
                    mock.patch.object(udf_common, "_now", return_value=now):
                outs.append(udf.FutOptBoard(*args, "Daily", now.date()))
        self.assertEqual(outs[0][0][4], 10)  # 12/17〜12/30(取引最終日)の営業日
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[0], outs[2])
        t = 10 / term.TRADING_DAYS
        self.assertAlmostEqual(outs[0][0][0], pricer.implied_price_vol("Call", 128.1, 128.0, 0.4, t), places=12)
        on_expiry = datetime(2026, 12, 30, 14, 0)
        with mock.patch.object(udf_common, "_today", return_value=on_expiry.date()), \
                mock.patch.object(udf_common, "_now", return_value=on_expiry):
            row = udf.FutOptBoard(*args, "Daily", on_expiry.date())[0]
            self.assertEqual(row[4], 0)  # 取引最終日は0
            self.assertEqual(row[:4], ["", "", "", ""])  # ボラは逆算できないので空欄(エラーにしない)
            self.assertEqual(row[5:], outs[0][0][5:])  # 先渡複利・DD・MD・CXはそのまま
            for bad in ("", "Session"):
                with self.subTest(time_decay=bad), self.assertRaisesRegex(ValueError, "TimeDecay"):
                    udf.FutOptBoard(*args, bad, on_expiry.date())

    def test_trade_risk_daily_mode(self):
        now = datetime(2026, 12, 16, 10, 0)
        t = term.daily_business_days(now.date(), EXPIRY) / term.TRADING_DAYS
        prem = pricer.black_premium("Put", 128.2, 127.5, 4.0, t)
        with mock.patch.object(udf_common, "_today", return_value=now.date()), \
                mock.patch.object(udf_common, "_now", return_value=now):
            out = udf.FutOptTradeRisk(["P"], [127.5], [prem], [128.2], [COUPON], [MATURITY], [DIRTY], [DELIVERY],
                                      [RISK_START], [EXPIRY], "Daily", now.date())
        self.assertAlmostEqual(out[0][4], 4.0, places=8)  # 同じ日数で作ったプレミアムを同じボラで再現
        self.assertEqual(out[0][9], 10)
        ref = pricer.black_greeks("Put", 128.2, 127.5, out[0][4], t)
        self.assertEqual(out[0][8], ref.theta)  # セータの1営業日も同じ T から

    def test_trade_risk_on_the_expiry_day(self):
        """取引最終日の当日(Daily は0日)はエラーにせず、ボラは空欄・グリークスは本源的価値のもの。"""
        on_expiry = datetime(2026, 12, 30, 10, 0)
        with mock.patch.object(udf_common, "_today", return_value=on_expiry.date()), \
                mock.patch.object(udf_common, "_now", return_value=on_expiry):
            out = udf.FutOptTradeRisk(["P", "C"], [128.5, 128.5], [0.32, 0.01], [128.2, 128.2], [COUPON] * 2,
                                      [MATURITY] * 2, [DIRTY] * 2, [DELIVERY] * 2, [RISK_START] * 2, [EXPIRY] * 2,
                                      "Daily", on_expiry.date())
        itm_put, otm_call = out
        self.assertEqual(itm_put[4], "")  # Price vol
        self.assertEqual(itm_put[5:10], [-1.0, 0.0, 0.0, 0.0, 0])  # デルタ・ガンマ・ベガ・セータ・Bus days
        self.assertEqual(otm_call[5:9], [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(itm_put[10], futures_options.EXPIRY_DAY_MESSAGE)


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
            out = udf.FutOptCtd("JGBZ6", REPO, "", T0)
            self.assertEqual(out, [[BASE], [FUT], [c.code], [c.coupon], [c.maturity], [c.conversion_factor]])
            self.assertEqual(udf.FutOptCtd("2026-12", REPO, None, T0), out)  # 限月の表記でもよい
            with self.assertRaisesRegex(ValueError, "Repo"):
                udf.FutOptCtd("JGBZ6", "", "", T0)
            with self.assertRaisesRegex(ValueError, "清算値"):
                udf.FutOptCtd("JGBH7", REPO, "", T0)

    def test_ctd_override(self):
        """CTDの上書き: その銘柄で、清算値・基準日は同じ。受渡適格でない・DBに無い銘柄はエラー。"""
        fut = jgb_futures.Contract(2026, 12)
        with self.store:
            auto = futures_options.ctd(self.store, "JGBZ6", T0, REPO)
            other = "JB380" if auto.code == "JB375" else "JB375"
            c = futures_options.ctd(self.store, "JGBZ6", T0, REPO, other.lower())
            self.assertEqual((c.base_date, c.settle, c.code), (BASE, FUT, other))
            b = {"JB375": (1.1, date(2034, 6, 20)), "JB380": (1.7, date(2035, 9, 20))}[other]
            self.assertEqual((c.coupon, c.maturity), b)
            self.assertEqual(c.conversion_factor, jgb_futures.conversion_factor(b[0], b[1], fut))
            with self.assertRaisesRegex(ValueError, "受渡適格"):
                futures_options.ctd(self.store, "JGBZ6", T0, REPO, "JB360")
            with self.assertRaisesRegex(ValueError, "銘柄情報"):
                futures_options.ctd(self.store, "JGBZ6", T0, REPO, "JB999")
        with mock.patch.object(udf_common, "_historical_store", lambda: self.store), \
                mock.patch.object(udf_common, "_today", return_value=T0):
            self.assertEqual(udf.FutOptCtd("JGBZ6", REPO, " " + other + " ", T0)[2], [other])

    def test_ctd_needs_closes_on_base_date(self):
        self.store.save_fut_settles([(date(2026, 10, 21), "2027-03", 127.0)])
        with self.store, self.assertRaisesRegex(ValueError, "引け値"):
            futures_options.ctd(self.store, "JGBH7", T0, REPO)


class TradeRiskTest(unittest.TestCase):
    def test_trade_rows(self):
        """約定の行を1回で: [Fwd yield, DD, MD, CX, Price vol, Delta, Gamma, Vega, Theta, Bus days, Message]。
        空欄の行は空欄、計算できない行は空欄にして Message に理由。"""
        now = datetime(2026, 12, 14, 10, 0)
        days = term.remaining_days(now, EXPIRY)
        t = days / term.TRADING_DAYS
        prem = pricer.black_premium("Put", 128.10, 128.0, 4.5, t)
        col = lambda v: [v, v, v, v]  # noqa: E731
        with mock.patch.object(udf_common, "_today", return_value=now.date()), \
                mock.patch.object(udf_common, "_now", return_value=now):
            out = udf.FutOptTradeRisk(["P", "", "C", "C"], [128.0, "", 127.0, 128.0], [prem, "", 1.0, prem],
                                      col(128.10), col(COUPON), col(MATURITY), col(DIRTY), col(DELIVERY),
                                      col(RISK_START), col(EXPIRY), "Continuous", now.date())
        self.assertEqual(len(out), 4)
        self.assertTrue(all(len(r) == futures_options.TRADE_COLUMNS for r in out))
        risk = udf._risk(COUPON, MATURITY, DIRTY, DELIVERY, RISK_START)
        self.assertEqual(out[0][:4], list(risk))
        vol = out[0][4]
        self.assertAlmostEqual(vol, 4.5, places=6)
        ref = pricer.black_greeks("Put", 128.10, 128.0, vol, t)
        self.assertEqual(out[0][5:9], [ref.delta, ref.gamma, ref.vega, ref.theta])
        self.assertEqual(out[0][9:], [days, ""])
        self.assertEqual(out[1], [""] * 11)  # 入力の無い行
        self.assertEqual(out[2][:10], [""] * 10)  # 本源的価値 1.1 以下
        self.assertNotEqual(out[2][10], "")
        self.assertIsInstance(out[3][4], float)
        with mock.patch.object(udf_common, "_today", return_value=now.date()), \
                self.assertRaisesRegex(ValueError, "行数"):
            udf.FutOptTradeRisk(["C"], [128.0, 129.0], [0.3], [128.1], [COUPON], [MATURITY], [DIRTY], [DELIVERY],
                                [RISK_START], [EXPIRY], "Continuous", now.date())


class _Frame:
    """get_history の表の代わり(index と列だけ)。"""

    def __init__(self, index, **cols):
        self.index, self._cols, self.columns = index, cols, list(cols)

    def __len__(self):
        return len(self.index)

    def __getitem__(self, name):
        return self._cols[name]


class TradesTest(unittest.TestCase):
    def test_frames(self):
        """ティックの表 → 約定(EVENT_TYPE=trade だけ)。時刻はUTC → JST。"""
        utc = [datetime(2026, 12, 14, 1, 0, 0), datetime(2026, 12, 14, 2, 0, 0), datetime(2026, 12, 14, 6, 13, 11)]
        df = _Frame(utc, EVENT_TYPE=["trade", "trade", "settlement price"], TRDPRC_1=[0.25, 0.26, 0.28],
                    TRDVOL_1=[5, 10, None])
        trades = tick_source.trades_from_frame(df)
        self.assertEqual(trades, [tick_source.Trade(datetime(2026, 12, 14, 10, 0), 0.25, 5.0),
                                  tick_source.Trade(datetime(2026, 12, 14, 11, 0), 0.26, 10.0)])

    def test_last_trade_at(self):
        """約定時の先物 = その時刻以前の最後の約定。直前の10分に無ければ since から読み直す。"""
        when, since = datetime(2026, 12, 14, 11, 0), datetime(2026, 12, 11, 15, 30)
        utc = [datetime(2026, 12, 14, 1, 59, 50), datetime(2026, 12, 14, 2, 0, 0), datetime(2026, 12, 14, 2, 0, 1)]
        df = _Frame(utc, EVENT_TYPE=["trade", "trade", "trade"], TRDPRC_1=[128.27, 128.28, 128.30], TRDVOL_1=[1, 2, 3])
        with mock.patch.object(tick_source, "_history", return_value=df) as h:
            self.assertEqual(tick_source.last_trade_at("JGBH7", when, since).price, 128.28)  # 同じ時刻まで、後は除く
            self.assertEqual(h.call_args[0][2], when - tick_source.FUTURES_WINDOW)
        empty = _Frame([], EVENT_TYPE=[], TRDPRC_1=[], TRDVOL_1=[])
        with mock.patch.object(tick_source, "_history", side_effect=[empty, df]) as h:
            self.assertEqual(tick_source.last_trade_at("JGBH7", when, since).price, 128.28)
            self.assertEqual(h.call_args[0][2], since)
        with mock.patch.object(tick_source, "_history", return_value=empty):
            self.assertIsNone(tick_source.last_trade_at("JGBH7", when, since))

    def test_trades_udf(self):
        """出来高のある行だけLSEGを読み、出来高が変わるまで読み直さない。価格ボラは約定時の先物と残りの期間から。"""
        today, now = date(2026, 12, 14), datetime(2026, 12, 14, 14, 0)
        expiry = date(2027, 1, 29)
        when = datetime(2026, 12, 14, 10, 30)
        trade = tick_source.Trade(when, 0.26, 10.0)
        calls = []

        def last_trade(ric, since, until):
            calls.append((ric, since, until))
            return trade if ric == "JGB1290A7" else None

        udf._trade_cache.clear()
        with mock.patch.object(udf_common, "_today", return_value=today), \
                mock.patch.object(udf_common, "_now", return_value=now), \
                mock.patch.object(tick_source, "last_trade", side_effect=last_trade), \
                mock.patch.object(tick_source, "last_trade_at", return_value=tick_source.Trade(when, 128.275, 1.0)) as fut:
            args = ("Call", [128.75, 129.0, 129.25], ["JGB1288A7", "JGB1290A7", "JGB1292A7"])
            out = udf.FutOptTrades(*args, ["", 12, 3], "JGBH7", expiry, "Continuous", today)
            self.assertEqual(out[0], ["", "", "", "", "", ""])  # 出来高なし → 読まない
            t = term.remaining_days(when, expiry) / term.TRADING_DAYS
            self.assertEqual(out[1][:4], [when, 0.26, 10.0, 128.275])
            self.assertAlmostEqual(out[1][4], pricer.implied_price_vol("Call", 128.275, 129.0, 0.26, t))
            self.assertEqual(out[1][5], "")
            self.assertTrue(out[2][5].startswith("No trade since 2026-12-11 15:30"))  # 前営業日の15:30から
            self.assertEqual(calls[0][1:], (datetime(2026, 12, 11, 15, 30), now))
            self.assertEqual(udf.FutOptTrades(*args, ["", 12, 3], "JGBH7", expiry, "Continuous", today), out)
            self.assertEqual(len(calls), 2)  # 出来高が同じなら読み直さない
            udf.FutOptTrades(*args, ["", 13, 3], "JGBH7", expiry, "Continuous", today)
            self.assertEqual(len(calls), 3)
            fut.assert_called_with("JGBH7", when, datetime(2026, 12, 11, 15, 30))
            with self.assertRaisesRegex(ValueError, "今日"):
                udf.FutOptTrades(*args, ["", 12, 3], "JGBH7", expiry, "Continuous", date(2026, 12, 11))

    def test_trades_daily_mode(self):
        """Daily: 約定時刻に関わらず、今日から取引最終日までの営業日数で逆算する。モードごとに別に覚える。"""
        today, now = date(2026, 12, 14), datetime(2026, 12, 14, 14, 0)
        expiry = date(2027, 1, 29)
        when = datetime(2026, 12, 14, 10, 30)
        udf._trade_cache.clear()
        with mock.patch.object(udf_common, "_today", return_value=today), \
                mock.patch.object(udf_common, "_now", return_value=now), \
                mock.patch.object(tick_source, "last_trade", return_value=tick_source.Trade(when, 0.26, 10.0)) as lt, \
                mock.patch.object(tick_source, "last_trade_at", return_value=tick_source.Trade(when, 128.275, 1.0)):
            args = ("Call", [129.0], ["JGB1290A7"], [12], "JGBH7", expiry)
            daily = udf.FutOptTrades(*args, "Daily", today)
            t = term.daily_business_days(today, expiry) / term.TRADING_DAYS
            self.assertAlmostEqual(daily[0][4], pricer.implied_price_vol("Call", 128.275, 129.0, 0.26, t))
            continuous = udf.FutOptTrades(*args, "Continuous", today)
            self.assertNotAlmostEqual(daily[0][4], continuous[0][4])
            self.assertEqual(lt.call_count, 2)  # モードを変えたら計算し直す

    def test_trades_error_row(self):
        """LSEGの失敗はその行のMessageに出し、少し後に読み直す。"""
        today = date(2026, 12, 14)
        udf._trade_cache.clear()
        clock = [datetime(2026, 12, 14, 14, 0)]
        with mock.patch.object(udf_common, "_today", return_value=today), \
                mock.patch.object(udf_common, "_now", side_effect=lambda: clock[0]), \
                mock.patch.object(tick_source, "last_trade", side_effect=RuntimeError("session")) as lt:
            out = udf.FutOptTrades("Put", [128.0], ["JGB1280M7"], [4], "JGBH7", date(2027, 1, 29), "Continuous", today)
            self.assertEqual(out[0][:5], ["", "", "", "", ""])
            self.assertIn("LSEG: session", out[0][5])
            udf.FutOptTrades("Put", [128.0], ["JGB1280M7"], [4], "JGBH7", date(2027, 1, 29), "Continuous", today)
            self.assertEqual(lt.call_count, 1)
            clock[0] += timedelta(seconds=61)
            udf.FutOptTrades("Put", [128.0], ["JGB1280M7"], [4], "JGBH7", date(2027, 1, 29), "Continuous", today)
            self.assertEqual(lt.call_count, 2)


if __name__ == "__main__":
    unittest.main()
