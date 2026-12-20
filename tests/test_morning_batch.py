"""
日次カーブDBを作るバッチ(engine/common/morning_batch.py)のリグレッションテスト。

LSEGのデータはPublicリポジトリに置けないため、historical_data.xlsx と同じ構成
(Mid: A列「日付」の見出し行+RIC行+日付×テナー / Fixing: 日付・TONA)の合成ブックを
一時フォルダに作って確認する。

実行方法:
    python -m unittest tests.test_morning_batch -v
"""

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import openpyxl  # noqa: E402

from engine.common import morning_batch  # noqa: E402
from engine.common.curve import bootstrap_curve  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.swap_pricing.historical.pricer import FIXED, SwapSpec, historical_swap_rate_series  # noqa: E402
from engine.common.market_data import Market  # noqa: E402
from engine.common.swap_pricer import price_swap  # noqa: E402
from engine.common.terms import SwapTerms  # noqa: E402
from tests.test_curve_repricing import SPOT_RATES  # noqa: E402
from tests.test_past_start import CONV, CONV_ARGS, _synthetic_fixings  # noqa: E402

DAYS = [date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28)]
TENORS = list(SPOT_RATES)  # Midシートの見出し(12M/24M/36M表記を含む)
FIXINGS = _synthetic_fixings(date(2026, 6, 1), date(2026, 9, 25))  # 9/28分は未公表


def _write_workbook(path: Path, missing=None, mid_days=DAYS):
    """missing: {日付: [欠損させるテナー]}(LSEGのエラー値 "#N/A" を入れる)。"""
    missing = missing or {}
    wb = openpyxl.Workbook()
    mid = wb.active
    mid.title = "Mid"
    mid.append(["ミッドレート ヒストリカル(%)"])
    mid.append(["期間: ..."])
    mid.append([])
    mid.append(["日付"] + TENORS)
    mid.append(["RIC"] + [f"JP{t}ONI=TRDT" for t in TENORS])
    for d in sorted(mid_days, reverse=True):  # LSEGと同じく新しい順
        mid.append([datetime(d.year, d.month, d.day)] + [
            "#N/A" if t in missing.get(d, []) else SPOT_RATES[t] for t in TENORS
        ])
    fixing = wb.create_sheet("Fixing")
    fixing.append(["TONA フィキシング(%)"])
    fixing.append([])
    fixing.append([])
    fixing.append(["日付", "TONA"])
    for d, r in sorted(FIXINGS.items(), reverse=True):
        fixing.append([datetime(d.year, d.month, d.day), r])
    wb.save(path)


def _write_config(path: Path, tenors):
    quoted = ", ".join(f'"{t}"' for t in tenors)
    path.write_text(f'builder = "convex_monotone"\ntenors = [{quoted}]\n', encoding="utf-8")


def _par5y(curve, index, as_of, spot):
    return price_swap(
        Market(as_of, curve, index),
        SwapTerms(spot, CONV, tenor="5Y"), notional=1.0, pay_rec="PAY",
    ).target_fixrate


class CurveBatchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.xlsx, self.config, self.db = tmp / "historical_data.xlsx", tmp / "c.toml", tmp / "h.db"
        _write_workbook(self.xlsx)
        _write_config(self.config, ["O/N"] + TENORS)
        self.settings = tmp / "settings.toml"
        self.settings.write_text("[history]\nstart = 2022-01-12\n", encoding="utf-8")
        # LSEGには接続しない。モックしていない取得は失敗扱い(バッチはその取得だけスキップする)。
        # 個々のテストのmock.patchはこれより内側なので、そちらが優先される
        offline = RuntimeError("テストではLSEGに接続しない")
        for target, name in [
            (morning_batch.jgb_source, "fetch_jgbs"),
            (morning_batch.jgb_source, "fetch_close_history"),
            (morning_batch.jgb_source, "fetch_matured_jgbs"),
            (morning_batch.futures_source, "fetch_settles"),
            (morning_batch.swaption_source, "fetch_premiums"),
            (morning_batch.do_spread_source, "fetch_closes"),
        ]:
            patch = mock.patch.object(target, name, side_effect=offline)
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, **kwargs):
        kwargs.setdefault("skip_jgb", True)  # LSEGに接続しない(JGBの取得はモックで別に確かめる)
        kwargs.setdefault("skip_vol", True)  # 同じく(プレミアムの取得はモックで別に確かめる)
        kwargs.setdefault("skip_do", True)  # 同じく(DO spreadの取得はモックで別に確かめる)
        kwargs.setdefault("settings_path", self.settings)
        return morning_batch.run(self.xlsx, self.config, self.db, log=lambda *_: None, **kwargs)

    def test_builds_curve_equal_to_direct_bootstrap_with_tona_as_on(self):
        summary = self._run()
        self.assertEqual(summary.built, DAYS)
        store = HistoricalStore(self.db)
        as_of = date(2026, 9, 25)
        quotes = {"O/N": FIXINGS[as_of], **SPOT_RATES}  # O/Nはその日のTONA実績
        boot = bootstrap_curve(as_of, quotes)
        self.assertIn("o/n", boot.used_tenors)
        stored = store.load(as_of)
        self.assertAlmostEqual(
            _par5y(stored.curve, stored.index, as_of, boot.spot_date),
            _par5y(boot.curve, boot.index, as_of, boot.spot_date),
            delta=1e-9,
        )

    def test_missing_on_is_skipped_and_recorded(self):
        """TONA実績が未公表の日(9/28)はO/N抜きで構築し、欠損として記録する。"""
        summary = self._run()
        self.assertEqual(summary.with_missing, {date(2026, 9, 28): ["O/N"]})

    def test_missing_tenor_builds_from_available(self):
        _write_workbook(self.xlsx, missing={date(2026, 9, 25): ["7Y", "15Y"]})
        summary = self._run()
        self.assertIn(date(2026, 9, 25), summary.built)
        self.assertEqual(summary.with_missing[date(2026, 9, 25)], ["7Y", "15Y"])
        as_of = date(2026, 9, 25)
        quotes = {"O/N": FIXINGS[as_of], **{t: r for t, r in SPOT_RATES.items() if t not in ("7Y", "15Y")}}
        boot = bootstrap_curve(as_of, quotes)
        stored = HistoricalStore(self.db).load(as_of)
        self.assertAlmostEqual(
            _par5y(stored.curve, stored.index, as_of, boot.spot_date),
            _par5y(boot.curve, boot.index, as_of, boot.spot_date),
            delta=1e-9,
        )

    def test_tenor_selection_and_incremental_rebuild(self):
        self._run()
        again = self._run()
        self.assertEqual((again.built, again.unchanged), ([], len(DAYS)))

        _write_config(self.config, [t for t in ["O/N"] + TENORS if t != "40Y"])
        changed = self._run()
        self.assertEqual(changed.built, DAYS)  # テナー選択を変えると作り直される
        self.assertEqual(self._run(rebuild=True).built, DAYS)

    def test_dates_dropped_from_workbook_are_kept_and_rebuilt_from_db(self):
        """xlsxの取得期間から外れた日も、DBの生レートから作り直せる。"""
        self._run()
        _write_workbook(self.xlsx, mid_days=DAYS[1:])  # 9/24がxlsxから外れる
        _write_config(self.config, TENORS)  # O/Nを外す
        summary = self._run()
        # 9/28は元々O/N抜き(TONA未公表)で作っていたので入力が変わらず、作り直さない
        self.assertEqual(summary.built, DAYS[:2])
        self.assertEqual(summary.unchanged, 1)
        self.assertEqual(HistoricalStore(self.db).dates(), DAYS)

    def test_historical_series_from_db(self):
        """DBのカーブとTONA実績で、過去起算のFIXED系列が計算できる。"""
        self._run()
        store = HistoricalStore(self.db)
        series = historical_swap_rate_series(
            SwapSpec(CONV, start=date(2026, 7, 1), tenor="2Y"), FIXED, fixings=store.fixings(), curves=store,
        )
        self.assertEqual([p.as_of_date for p in series], DAYS)

    def test_japanese_holidays_are_not_built(self):
        """祝日(2026-09-22 国民の休日)にLSEGの値があっても、その日のカーブは作らない。"""
        holiday = date(2026, 9, 22)
        _write_workbook(self.xlsx, mid_days=DAYS + [holiday])
        summary = self._run()
        self.assertEqual(summary.holidays, [holiday])
        self.assertNotIn(holiday, HistoricalStore(self.db).dates())

    def test_udf_historical_rates_aligns_legs(self):
        """UDF HistoricalRates: 空の行は空欄の列、各脚は1本ずつ計算した値と一致する。"""
        from unittest import mock

        from engine.common import udf_common
        from engine.swap_pricing import udf

        self._run()
        store = HistoricalStore(self.db)
        conv = list(CONV_ARGS)
        table = [["", "5y", ""] + conv, ["", "", ""] + ["", "", "", ""], ["", "10Y", ""] + conv]
        with mock.patch.object(udf_common, "_historical_store", lambda: store):
            rows = udf.HistoricalRates(table, "rolling", udf_common._today())
            single = udf.HistoricalRate("", "10Y", "", *conv, "ROLLING", udf_common._today())
        self.assertEqual(rows[0], ["Date", "A", "B", "C"])
        self.assertEqual([r[0] for r in rows[1:]], DAYS)
        self.assertTrue(all(r[2] == "" for r in rows[1:]))
        self.assertEqual([r[3] for r in rows[1:]], [r[1] for r in single[1:]])

    def test_udf_historical_rates_without_legs_returns_dates(self):
        from unittest import mock

        from engine.common import udf_common
        from engine.swap_pricing import udf

        self._run()
        with mock.patch.object(udf_common, "_historical_store", lambda: HistoricalStore(self.db)):
            rows = udf.HistoricalRates([[""] * 7] * 3, "FIXED", udf_common._today())
        self.assertEqual(rows[1:], [[d, "", "", ""] for d in DAYS])

    def _premiums(self):
        from engine.common.swaption_source import PremiumQuote

        return [
            PremiumQuote(date(2026, 9, 24), "1Yx10Y", 450.0, 2.9),
            PremiumQuote(date(2026, 9, 25), "1Yx10Y", 455.0, 2.9),
            PremiumQuote(date(2026, 9, 25), "1Mx1Y", 7.0, 1.2),
            PremiumQuote(date(2026, 9, 26), "1Yx10Y", 460.0, 2.9),  # 土曜(カーブが無い)
        ]

    def test_vols_are_computed_from_premiums_and_the_curve_of_the_day(self):
        import QuantLib as ql
        from unittest import mock

        from engine.common.option.swaption.convert import PremiumConverter
        from engine.common.swaption_source import FIRST_DATE

        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=self._premiums()) as fetch:
            self._run(skip_vol=False)
        self.assertEqual(fetch.call_args.args[0], FIRST_DATE)  # 初回は最初の日から
        store = HistoricalStore(self.db)
        vols = store.vol_quotes()
        self.assertEqual(sorted(vols), [date(2026, 9, 24), date(2026, 9, 25)])  # カーブの無い日は作らない
        as_of = date(2026, 9, 25)
        ql.Settings.instance().evaluationDate = ql.Date.from_date(as_of)
        expected = PremiumConverter(store.load(as_of).curve, as_of).convert("1Yx10Y", 455.0).vol
        self.assertAlmostEqual(vols[as_of]["1Yx10Y"], expected, places=12)
        self.assertEqual(set(vols[as_of]), {"1Yx10Y", "1Mx1Y"})

    def test_swaption_forwards_are_built_for_the_whole_grid(self):
        import QuantLib as ql

        from engine.common.option.swaption.convert import PremiumConverter
        from engine.common.swaption_source import labels

        self._run()
        store = HistoricalStore(self.db)
        forwards = store.swaption_forwards(labels())
        self.assertEqual(sorted(forwards), store.dates())  # プレミアムが無くてもカーブのある全日付
        self.assertTrue(all(set(rows) == set(labels()) for rows in forwards.values()))
        as_of = store.dates()[1]
        ql.Settings.instance().evaluationDate = ql.Date.from_date(as_of)
        v = PremiumConverter(store.load(as_of).curve, as_of).convert("1Yx10Y", 455.0)
        self.assertAlmostEqual(forwards[as_of]["1Yx10Y"].forward, v.forward, places=12)
        self.assertAlmostEqual(forwards[as_of]["1Yx10Y"].annuity, v.annuity, places=12)

    def test_second_run_fetches_from_overlap_and_skips_unchanged_days(self):
        from datetime import timedelta
        from unittest import mock

        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=self._premiums()):
            self._run(skip_vol=False)
        logs = []
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=[]) as fetch:
            morning_batch.run(self.xlsx, self.config, self.db, log=logs.append, skip_jgb=True, skip_vol=False,
                              settings_path=self.settings)
        self.assertEqual(fetch.call_args_list[0].args[0],
                         date(2026, 9, 26) - timedelta(days=morning_batch.PREMIUM_OVERLAP_DAYS))
        self.assertIn("ボラ計算: 新規/更新 0日 / 変更なし 2日", "\n".join(logs))

    def test_new_grid_labels_are_fetched_from_the_first_date(self):
        from datetime import timedelta
        from unittest import mock

        from engine.common.swaption_source import FIRST_DATE, labels

        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=self._premiums()):
            self._run(skip_vol=False)
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=[]) as fetch:
            self._run(skip_vol=False)
        overlap = date(2026, 9, 26) - timedelta(days=morning_batch.PREMIUM_OVERLAP_DAYS)
        self.assertEqual(len(fetch.call_args_list), 2)
        start, end, names = fetch.call_args_list[1].args
        self.assertEqual((start, end), (FIRST_DATE, overlap - timedelta(days=1)))
        self.assertEqual(set(names), set(labels()) - {"1Yx10Y", "1Mx1Y"})  # 保存済みの銘柄は取り直さない

    def test_missing_past_premiums_are_fetched_from_the_start(self):
        # 取得済みの最初の日が設定の開始日より後なら、足りない過去分を全銘柄で取り、2回目は取らない
        from unittest import mock

        from engine.common.swaption_source import FIRST_DATE, PremiumQuote, labels

        HistoricalStore(self.db).save_swaption_premiums(
            [PremiumQuote(date(2026, 9, 24), n, 450.0, 2.9) for n in labels()],
        )
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=[]) as fetch:
            self._run(skip_vol=False)
        # 毎朝の差分(9/24の PREMIUM_OVERLAP_DAYS 日前から)の前日まで
        self.assertEqual(fetch.call_args_list[-1].args, (FIRST_DATE, date(2026, 9, 13)))
        self.assertEqual(HistoricalStore(self.db).fetch_coverage(morning_batch.SWAPTION_COVERAGE), FIRST_DATE)
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=[]) as fetch:
            self._run(skip_vol=False)
        self.assertEqual(len(fetch.call_args_list), 1)  # 差分だけ

    def test_old_vol_rows_without_premiums_are_removed(self):
        from unittest import mock

        HistoricalStore(self.db).save_vol_quotes({date(2026, 9, 22): {"1Yx10Y": 66.0}})  # 以前の =R の値
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=self._premiums()):
            self._run(skip_vol=False)
        self.assertNotIn(date(2026, 9, 22), HistoricalStore(self.db).vol_quotes())

    def test_old_vol_rows_are_kept_until_premiums_are_fetched(self):
        # 初回の取得に失敗したとき(プレミアムが1件も無い)は、以前の vol_quotes を消さない
        from unittest import mock

        HistoricalStore(self.db).save_vol_quotes({date(2026, 9, 25): {"1Yx10Y": 66.0}})
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", side_effect=RuntimeError("429")):
            self._run(skip_vol=False)
        self.assertEqual(HistoricalStore(self.db).vol_quotes(), {date(2026, 9, 25): {"1Yx10Y": 66.0}})
        # プレミアムの最終日より後の日付も残す(まだプレミアムが無いだけかもしれない)
        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=self._premiums()[:1]):
            self._run(skip_vol=False)
        vols = HistoricalStore(self.db).vol_quotes()
        self.assertEqual(vols[date(2026, 9, 25)], {"1Yx10Y": 66.0})
        self.assertIn(date(2026, 9, 24), vols)

    def test_premium_fetch_failure_does_not_abort_the_batch(self):
        from unittest import mock

        with mock.patch.object(morning_batch.swaption_source, "fetch_premiums",
                               side_effect=RuntimeError("Workspaceに繋がりません")):
            summary = self._run(skip_vol=False)
        self.assertEqual(summary.built, DAYS)
        self.assertEqual(HistoricalStore(self.db).vol_quotes(), {})

    def test_empty_workbook_is_rejected(self):
        _write_workbook(self.xlsx, mid_days=[])
        with self.assertRaisesRegex(ValueError, "Midシートにデータがありません"):
            self._run()

    def test_only_closes_until_yesterday_are_saved(self):
        """どの取得も今日の値は保存しない(今日はブックがライブで見る)。"""
        from engine.common.jgb_source import JgbClose, JgbRecord
        from engine.common.swaption_source import PremiumQuote

        today = DAYS[-1]  # 9/28 を今日として流す → 9/25 まで
        bonds = [JgbRecord("JB380", "JP03800067=", "", 1.7, date(2035, 9, 20))]
        closes = [JgbClose(DAYS[1], "JB380", 2.94)]
        premiums = [PremiumQuote(DAYS[1], "1Yx10Y", 455.0, 2.9), PremiumQuote(today, "1Yx10Y", 460.0, 2.9)]
        fut = morning_batch.futures_source.FuturesFetch(
            [(DAYS[1], "2026-12", 126.5), (today, "2026-12", 126.6)], [], [],
        )
        with mock.patch.object(morning_batch.jgb_source, "fetch_jgbs", return_value=(bonds, closes)) as jgbs,                 mock.patch.object(morning_batch.futures_source, "fetch_settles", return_value=fut) as futs,                 mock.patch.object(morning_batch.swaption_source, "fetch_premiums", return_value=premiums) as prem:
            summary = self._run(skip_jgb=False, skip_vol=False, today=today)
        until = date(2026, 9, 27)
        self.assertEqual(jgbs.call_args.args, (date(2022, 1, 12), until))  # 空のDBは設定の開始日から
        self.assertEqual(futs.call_args.args[1], until)
        self.assertEqual(prem.call_args.args[1], until)
        self.assertEqual(summary.built, DAYS[:2])  # 9/28 のMidは取り込まない
        store = HistoricalStore(self.db)
        self.assertEqual(sorted(store.quotes()), DAYS[:2])
        self.assertEqual(store.fut_settles()["2026-12"], {DAYS[1]: 126.5})
        self.assertEqual(sorted(store.swaption_premiums()), [DAYS[1]])

    def test_jgbs_are_synced_from_lseg(self):
        from unittest import mock

        from engine.common.jgb_source import JgbClose, JgbRecord

        bonds = [JgbRecord("JB380", "JP03800067=", "JP1103801RA7", 1.7, date(2035, 9, 20))]
        closes = [JgbClose(date(2026, 10, 16), "JB380", 2.94)]
        with mock.patch.object(morning_batch.jgb_source, "fetch_jgbs", return_value=(bonds, closes)):
            summary = self._run(skip_jgb=False)
        self.assertEqual(summary.built, DAYS)
        store = HistoricalStore(self.db)
        self.assertEqual(store.jgb_bond("JB380"), tuple(bonds[0]))
        self.assertEqual(store.jgb_close("JB380", date(2026, 10, 19)), (date(2026, 10, 16), 2.94))
        self.assertIsNone(store.jgb_close("JB380", date(2026, 10, 15)))  # その日以前の引け値だけ

    def test_lseg_failure_does_not_abort_the_batch(self):
        from unittest import mock

        with mock.patch.object(
            morning_batch.jgb_source, "fetch_jgbs", side_effect=RuntimeError("Workspaceに繋がりません"),
        ):
            summary = self._run(skip_jgb=False)
        self.assertEqual(summary.built, DAYS)
        self.assertIsNone(HistoricalStore(self.db).jgb_bond("JB380"))

    # --- 実行の記録(batch_runs。ControlシートのDataStatusが判定に使う) ---

    def _last_run(self):
        return HistoricalStore(self.db).last_batch_run()

    def test_records_successful_run(self):
        """全部をやり遂げた実行だけを成功として、終わった時刻(秒まで)を記録する。"""
        with mock.patch.object(morning_batch, "sync_jgbs", return_value=None),                 mock.patch.object(morning_batch, "sync_matured_jgbs", return_value=None),                 mock.patch.object(morning_batch, "sync_futures", return_value=None),                 mock.patch.object(morning_batch, "sync_swaption_premiums", return_value=None),                 mock.patch.object(morning_batch, "sync_do_spreads", return_value=None):
            self._run(skip_jgb=False, skip_vol=False, skip_do=False,
                      clock=lambda: datetime(2026, 11, 19, 7, 30, 5, 123456))
        run = self._last_run()
        self.assertEqual(run.finished_at, "2026-11-19 07:30:05")
        self.assertTrue(run.ok)
        self.assertEqual(run.message, "")

    def test_skipped_or_failed_fetch_is_recorded_as_failure(self):
        """LSEGの取得を省略した・失敗してスキップした実行は、データが最新でないので失敗として記録する。"""
        self._run()  # 省略(skip_jgb・skip_vol)
        run = self._last_run()
        self.assertFalse(run.ok)
        self.assertIn("省略", run.message)
        self._run(skip_jgb=False, skip_vol=False, skip_do=False)  # setUpのモックでLSEGの取得はすべて失敗する
        run = self._last_run()
        self.assertFalse(run.ok)
        self.assertIn("JGB取得", run.message)
        self.assertIn("スワップション", run.message)
        self.assertIn("DO spread", run.message)

    # --- DO spread(⑩) ---

    def test_do_spreads_first_run_then_overlap_until_yesterday(self):
        from engine.common.do_spread_source import DoSpreadQuote

        today = date(2026, 11, 30)
        rows = [DoSpreadQuote(date(2026, 11, 27), "3M", "10Y", 53.0),
                DoSpreadQuote(today, "3M", "10Y", 54.0)]  # 今日の値は保存しない
        with mock.patch.object(morning_batch.do_spread_source, "fetch_closes", return_value=rows) as fetch:
            self._run(skip_do=False, today=today)
        until = date(2026, 11, 29)
        self.assertEqual(fetch.call_args.args, (until - timedelta(days=morning_batch.DO_FIRST_DAYS), until))
        store = HistoricalStore(self.db)
        self.assertEqual(store.do_spreads_on(date(2026, 11, 27)), {"3M": {"10Y": 53.0}})
        self.assertEqual(store.do_spreads_on(today), {})
        with mock.patch.object(morning_batch.do_spread_source, "fetch_closes", return_value=[]) as fetch:
            self._run(skip_do=False, today=date(2026, 12, 1))
        last = date(2026, 11, 27) - timedelta(days=morning_batch.DO_OVERLAP_DAYS)
        self.assertEqual(fetch.call_args.args, (last, date(2026, 11, 30)))  # 保存済みの最終日の少し前から

    def test_exception_is_recorded_and_raised(self):
        with mock.patch.object(morning_batch, "read_historical_workbook", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                self._run(clock=lambda: datetime(2026, 11, 19, 8, 0, 0))
        run = self._last_run()
        self.assertEqual(run.finished_at, "2026-11-19 08:00:00")
        self.assertFalse(run.ok)
        self.assertIn("locked", run.message)


if __name__ == "__main__":
    unittest.main()
