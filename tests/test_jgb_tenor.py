"""
国債の代表年限の利回り(engine/common/jgb_tenor.py)と、その材料(償還済みの銘柄の取得)・PCAのデータセット swap_jgb のテスト。

実行方法:
    python -m unittest tests.test_jgb_tenor -v
    (合成データ。新発の枠(DBに初めて引け値が出た日から。利率変更で同じ償還日の2銘柄を含む)を外すこと、単利から
     計算し直した複利を残存で按分すること、入力が同じ日は計算し直さないこと、ISINからRICを作ること、償還済みの銘柄の
     過去分を1回だけ取ること、PCAのデータセット swap_jgb にスワップと国債が並ぶことを確かめる)
"""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common import asw, bond, history, jgb_source, jgb_tenor as jt, morning_batch  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402

TRADE = date(2026, 12, 11)  # 金曜 → 受渡 12/14
SETTLE = bond.settlement_date(TRADE, 1)


def _records():
    # 10年: 償還日は3か月ごと。最新の枠(2036-09-20)には利率変更の新しい回号(JB385)と前の回号(JB384)
    return [
        JgbRecord("JB380", "JP03800067=", "", 1.0, date(2035, 9, 20)),
        JgbRecord("JB381", "JP03810067=", "", 1.1, date(2035, 12, 20)),
        JgbRecord("JB382", "JP03820067=", "", 1.2, date(2036, 3, 20)),
        JgbRecord("JB383", "JP03830067=", "", 1.3, date(2036, 6, 20)),
        JgbRecord("JB384", "JP03840067=", "", 1.4, date(2036, 9, 20)),
        JgbRecord("JB385", "JP03850067=", "", 1.6, date(2036, 9, 20)),
    ]


# 初めて引け値が出た日(=新発として扱い始める日)
FIRST = {"JB380": date(2025, 10, 2), "JB381": date(2026, 1, 6), "JB382": date(2026, 4, 2),
         "JB383": date(2026, 7, 2), "JB384": date(2026, 10, 6), "JB385": date(2026, 12, 3)}


def _bonds():
    return [jt.Bond(r.code, "10Y", r.coupon, r.maturity, FIRST[r.code]) for r in _records()]


def _simple(m: date) -> float:  # 残存に比例する単利(%)
    return 2.0 + 0.1 * (m - SETTLE).days / 365.0


class TenorTest(unittest.TestCase):
    def test_kind_and_label(self):
        self.assertEqual([jt.kind_of(c) for c in ("JN466", "JS150", "JB380", "JL180", "JX80", "JU19", "XX1")],
                         ["2Y", "5Y", "10Y", "20Y", "30Y", "40Y", None])
        self.assertEqual(jt.label("10Y"), "JGB10Y")

    def test_excludes_current_maturity_slot_from_first_close(self):
        bonds = _bonds()
        self.assertEqual(jt.prior_slots(bonds, TRADE)[:2], [date(2036, 6, 20), date(2036, 3, 20)])
        # JB384 の引け値が出る前日は、JB383 の枠がカレント
        self.assertEqual(jt.prior_slots(bonds, date(2026, 10, 5))[0], date(2036, 3, 20))

    def test_interpolates_compound_from_simple(self):
        bonds = {"10Y": _bonds()}
        simple = {b.code: _simple(b.maturity) for b in bonds["10Y"]}
        simple["JB384"] = simple["JB385"] = 9.99  # 新発の枠は使われないはず
        r = {x.kind: x for x in jt.compute_day(TRADE, bonds, simple)}["10Y"]
        self.assertEqual((r.short, r.long), (date(2035, 12, 20), date(2036, 3, 20)))
        comp = {c: asw.spot_bond(bond.Jgb(b.coupon, b.maturity), simple[c], TRADE).compound_yield
                for c, b in ((b.code, b) for b in bonds["10Y"])}
        t_s, t_l = [(m - SETTLE).days / 365.0 for m in (r.short, r.long)]
        w = (9.25 - t_s) / (t_l - t_s)
        self.assertAlmostEqual(r.weight_long, w, places=12)
        self.assertAlmostEqual(r.value, comp["JB381"] + w * (comp["JB382"] - comp["JB381"]), places=12)

    def test_no_value_when_a_bracketing_bond_has_no_close(self):
        bonds = {"10Y": _bonds()}
        simple = {b.code: _simple(b.maturity) for b in bonds["10Y"]}
        del simple["JB381"]
        self.assertEqual(jt.compute_day(TRADE, bonds, simple), [])


class BuildTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self._tmp.name) / "historical.db")
        self.store.save_jgb_bonds(_records())
        closes = []
        for code, first in FIRST.items():
            m = next(r.maturity for r in _records() if r.code == code)
            closes += [JgbClose(d, code, _simple(m)) for d in (first, date(2026, 12, 10), TRADE) if d >= first]
        self.store.save_jgb_closes(closes)

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_saves_and_skips_unchanged_days(self):
        logs = []
        jt.build(self.store, log=logs.append)
        got = self.store.jgb_tenor_yields()
        self.assertIn("10Y", got[TRADE])
        self.assertNotIn("2Y", got[TRADE])  # 2年債が無い
        hashes = self.store.jgb_tenor_input_hashes()
        logs.clear()
        jt.build(self.store, log=logs.append)
        self.assertTrue(any("新規/更新 0日" in x for x in logs))
        # 引け値が変われば、その日だけ計算し直す
        self.store.save_jgb_closes([JgbClose(TRADE, "JB381", 1.0)])
        jt.build(self.store, log=lambda *_: None)
        after = self.store.jgb_tenor_input_hashes()
        self.assertNotEqual(after[TRADE], hashes[TRADE])
        self.assertEqual(after[date(2026, 12, 10)], hashes[date(2026, 12, 10)])
        self.assertNotAlmostEqual(self.store.jgb_tenor_yields()[TRADE]["10Y"], got[TRADE]["10Y"])

    def test_swap_jgb_dataset_has_both(self):
        self.store.save_quotes({TRADE: {"10Y": 1.5}})
        jt.build(self.store, log=lambda *_: None)
        rows = history.load_history(history.parse_dataset("swap_jgb"), self.store)
        self.assertEqual(rows[TRADE]["10Y"], 1.5)
        self.assertAlmostEqual(rows[TRADE]["JGB10Y"], self.store.jgb_tenor_yields()[TRADE]["10Y"])
        self.assertNotIn("JGB10Y", history.load_history(history.SWAP, self.store)[TRADE])
        self.assertEqual(history.UNIT_BP[history.SWAP_JGB], 100.0)


class MaturedTest(unittest.TestCase):
    START = date(2022, 1, 12)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self._tmp.name) / "historical.db")

    def tearDown(self):
        self._tmp.cleanup()

    def test_ric_from_isin(self):
        self.assertEqual(jgb_source.ric_from_isin("JP1024081L11"), "JP04080042=")  # 2年 408回
        self.assertEqual(jgb_source.ric_from_isin("JP1103451GC0"), "JP03450067=")  # 10年 345回
        self.assertEqual(jgb_source.ric_from_isin("JP14000117B7"), "JP00010054=")  # 40年 1回
        self.assertIsNone(jgb_source.ric_from_isin("JP1071001234"))  # 種類が違う
        self.assertIsNone(jgb_source.ric_from_isin(None))

    def test_fetches_matured_once(self):
        bonds = [JgbRecord("JN408", "JP04080042=", "JP1024081L11", 0.1, date(2022, 1, 1)),
                 JgbRecord("JN440", "JP04400042=", "", 0.1, date(2024, 8, 1))]
        closes = [JgbClose(date(2022, 1, 12), "JN440", 0.01)]
        until = date(2026, 12, 18)
        with mock.patch.object(morning_batch.jgb_source, "fetch_matured_jgbs", return_value=(bonds, closes)) as f:
            self.assertIsNone(morning_batch.sync_matured_jgbs(self.store, self.START, lambda *_: None, until))
        self.assertEqual(f.call_args.args, (self.START, until, until))
        self.assertEqual(self.store.jgb_bond("JN440").maturity, date(2024, 8, 1))
        self.assertEqual(self.store.fetch_coverage(morning_batch.MATURED_JGB_COVERAGE), self.START)
        with mock.patch.object(morning_batch.jgb_source, "fetch_matured_jgbs") as f:
            morning_batch.sync_matured_jgbs(self.store, self.START, lambda *_: None, until)
        f.assert_not_called()
        # 開始日を早めたら取り直す
        with mock.patch.object(morning_batch.jgb_source, "fetch_matured_jgbs", return_value=([], [])) as f:
            morning_batch.sync_matured_jgbs(self.store, date(2021, 1, 4), lambda *_: None, until)
        f.assert_called_once()

    def test_failure_is_retried_next_time(self):
        logs = []
        with mock.patch.object(morning_batch.jgb_source, "fetch_matured_jgbs", side_effect=RuntimeError("繋がりません")):
            msg = morning_batch.sync_matured_jgbs(self.store, self.START, logs.append, date(2026, 12, 18))
        self.assertIn("償還済みのJGB", msg)
        self.assertIsNone(self.store.fetch_coverage(morning_batch.MATURED_JGB_COVERAGE))


if __name__ == "__main__":
    unittest.main()
