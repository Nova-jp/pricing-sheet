"""
長期国債先物のインボイススプレッド(engine/common/invoice_spread.py)と、それを使うUDF
(ASWPricerの AswInvoiceTable、FutBasisの FutInvoiceHistory・FutInvoiceOverlay)、フィードの先物の行のテスト。

実行方法:
    python -m unittest tests.test_invoice_spread -v
    (LSEGのデータには依存しない。平らなカーブと架空の清算値・引け値・TONA実績を一時DBに入れて確かめる)
"""

import math
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import QuantLib as ql

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common import bond, invoice_spread, reference_rate, udf_common  # noqa: E402
from engine.common import jgb_futures as jf  # noqa: E402
from engine.common.historical_store import HistoricalStore, discount_grid  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.common.live_feed import Dataset, DatasetFeed  # noqa: E402
from engine.common.market_data import Market  # noqa: E402
from engine.fut import udf as fut_udf  # noqa: E402
from engine.swap_pricing.asw import invoice as asw_invoice  # noqa: E402

SEP, DEC, MAR = jf.Contract(2026, 9), jf.Contract(2026, 12), jf.Contract(2027, 3)
# 9月限の取引最終日は 2026-09-14。9/15 から期近は12月限
DATES = [date(2026, 9, 11), date(2026, 9, 14), date(2026, 9, 15)]
SETTLES = [
    (DATES[0], "2026-09", 125.70), (DATES[1], "2026-09", 125.82),
    (DATES[0], "2026-12", 125.10), (DATES[1], "2026-12", 125.30), (DATES[2], "2026-12", 125.00),
]
BONDS = [
    JgbRecord("JB373", "JP103730GD12=", "JP1103731", 0.6, date(2033, 12, 20)),
    JgbRecord("JB380", "JP103800GF12=", "JP1103801", 1.7, date(2035, 9, 20)),
    JgbRecord("JL190", "JP201900GF12=", "JP1201901", 1.9, date(2044, 9, 20)),  # 20年債(受渡適格でない)
]
YIELDS = {"JB373": 2.60, "JB380": 2.80, "JL190": 3.30}
FIXINGS = {date(2026, 9, 10): 0.977, date(2026, 9, 11): 0.978, date(2026, 9, 14): 0.976}
FLAT = 0.02  # 連続複利


def _flat(d: date) -> ql.YieldTermStructureHandle:
    return ql.YieldTermStructureHandle(ql.FlatForward(ql.Date.from_date(d), FLAT, ql.Actual365Fixed()))


def _market(d: date) -> Market:
    curve = _flat(d)
    return Market(d, curve, ql.Tonar(curve))


def _quotes(d: date):
    i = DATES.index(d)
    return [jf.BondQuote(b.code, b.coupon, b.maturity, YIELDS[b.code] + 0.01 * i) for b in BONDS]


class DefinitionTest(unittest.TestCase):
    def test_implied_yield_is_compound_yield_of_invoice_at_delivery(self):
        iy = invoice_spread.implied_yield(DEC, 125.0, 0.6, date(2033, 12, 20))
        self.assertEqual(iy.delivery, date(2026, 12, 21))
        self.assertEqual(iy.conversion_factor, jf.conversion_factor(0.6, date(2033, 12, 20), DEC))
        self.assertAlmostEqual(iy.invoice_price, 125.0 * iy.conversion_factor, places=12)
        # 求めた複利で受渡日に評価し直すと、受渡価格+経過利子に戻る
        jgb = bond.Jgb(0.6, date(2033, 12, 20))
        b = bond.ql_bond(jgb, "no_leap")
        rate = ql.InterestRate(iy.implied_yield / 100, bond.NO_LEAP, ql.Compounded, ql.Semiannual)
        dirty = ql.BondFunctions.cleanPrice(b, rate, ql.Date.from_date(iy.delivery)) + \
            ql.BondFunctions.accruedAmount(b, ql.Date.from_date(iy.delivery))
        self.assertAlmostEqual(dirty, iy.invoice_price + bond.accrued_interest(jgb, iy.delivery), places=8)
        # 先物が高いほど利回りは低い
        self.assertLess(invoice_spread.implied_yield(DEC, 126.0, 0.6, date(2033, 12, 20)).implied_yield, iy.implied_yield)

    def test_forward_mms_on_flat_curve(self):
        """平らなカーブ(連続複利2%)のフォワードMMSは、年1回・半年複利に直した値に近い(Act/365の日数のずれ程度)。"""
        quote = jf.BondQuote("JB373", 0.6, date(2033, 12, 20), 2.6)
        inv = invoice_spread.invoice_spread(_market(DATES[-1]), DEC, 125.0, quote)
        self.assertEqual(inv.swap_start, date(2026, 12, 21))
        self.assertEqual(inv.swap_end, date(2033, 12, 20))
        self.assertAlmostEqual(inv.mms_pa, (math.exp(FLAT) - 1) * 100, delta=0.005)
        self.assertAlmostEqual(inv.mms_sa, (math.exp(FLAT / 2) - 1) * 200, delta=0.005)
        self.assertAlmostEqual(inv.spread_pa, inv.implied_yield - inv.mms_pa, places=14)
        self.assertAlmostEqual(inv.spread_sa, inv.implied_yield - inv.mms_sa, places=14)

    def test_delivery_on_or_before_valuation_date_is_error(self):
        quote = jf.BondQuote("JB373", 0.6, date(2033, 12, 20), 2.6)
        with self.assertRaisesRegex(ValueError, "評価日"):
            invoice_spread.invoice_spread(_market(date(2026, 9, 24)), SEP, 125.0, quote)

    def test_resolve_contract(self):
        self.assertEqual(invoice_spread.resolve_contract("C1", date(2026, 9, 14)), SEP)  # 取引最終日まではその限月
        self.assertEqual(invoice_spread.resolve_contract("c1", date(2026, 9, 15)), DEC)
        self.assertEqual(invoice_spread.resolve_contract("C2", date(2026, 9, 15)), MAR)
        self.assertEqual(invoice_spread.resolve_contract("2026-12", date(2026, 9, 15)), DEC)


class _StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = HistoricalStore(Path(self._tmp.name) / "historical.db")
        for d in DATES:
            self.store.save_curve(d, "flat", f"h{d}", ["1Y"], [], discount_grid(_flat(d), d))
        self.store.save_fut_settles(SETTLES)
        self.store.save_jgb_bonds(BONDS)
        self.store.save_jgb_closes([JgbClose(d, q.code, q.simple_yield) for d in DATES for q in _quotes(d)])
        self.store.save_fixings(FIXINGS)
        self.steps = [jf.RepoStep(date(2026, 9, 1), 0.98)]
        invoice_spread.build(self.store, log=lambda *_: None, steps=self.steps)


class BuildTest(_StoreTest):
    def test_rows_match_compute_with_ctd(self):
        stored = self.store.fut_invoice()
        self.assertEqual(sorted(stored), ["2026-09", "2026-12"])
        self.assertEqual(sorted(stored["2026-09"]), DATES[:2])  # 取引最終日より後は計算しない
        self.assertEqual(sorted(stored["2026-12"]), DATES)
        for d in DATES:
            for label, points in stored.items():
                if d not in points:
                    continue
                c = jf.Contract.parse(label)
                price = dict(((x, k), p) for x, k, p in SETTLES)[(d, label)]
                ctd = jf.cheapest(jf.basis_table(c, price, d, _quotes(d), 0.98))
                inv = invoice_spread.invoice_spread(self.store_market(d), c, price, invoice_spread.ctd_quote(ctd))
                settle, repo, code, implied, pa, sa = points[d]
                self.assertEqual((settle, repo, code), (price, 0.98, ctd.code))
                self.assertAlmostEqual(implied, inv.implied_yield, places=12)
                self.assertAlmostEqual(pa, inv.mms_pa, places=10)
                self.assertAlmostEqual(sa, inv.mms_sa, places=10)

    def store_market(self, d):
        stored = self.store.load(d)
        return Market(d, stored.curve, stored.index)

    def test_unchanged_inputs_are_not_recomputed(self):
        with mock.patch.object(invoice_spread, "compute_day", side_effect=AssertionError("計算し直した")):
            invoice_spread.build(self.store, log=lambda *_: None, steps=self.steps)

    def test_days_without_repo_step_are_skipped(self):
        invoice_spread.build(
            self.store, log=lambda *_: None, steps=[jf.RepoStep(date(2026, 9, 15), 0.98)],
        )
        self.assertEqual({d for p in self.store.fut_invoice().values() for d in p}, {date(2026, 9, 15)})


class FutBasisUdfTest(_StoreTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(udf_common, "_historical_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        fut_udf._invoice_cached.cache_clear()

    def test_history_is_front_series_with_roll(self):
        rows = fut_udf.FutInvoiceHistory("SA", DATES[-1])
        self.assertEqual(rows[0], fut_udf.INVOICE_HEADER)
        self.assertEqual([(r[0], r[1], r[3]) for r in rows[1:]], [
            (DATES[0], "2026-09", 0), (DATES[1], "2026-09", 0), (DATES[2], "2026-12", 1),
        ])
        for r in rows[1:]:
            self.assertAlmostEqual(r[9], r[6] - r[8], places=14)

    def test_history_until_trade_date(self):
        rows = fut_udf.FutInvoiceHistory("", DATES[0])
        self.assertEqual([r[0] for r in rows[1:]], [DATES[0]])
        self.assertAlmostEqual(rows[1][9], rows[1][6] - rows[1][7], places=14)  # 空欄はPA

    def test_overlay(self):
        rows = fut_udf.FutInvoiceOverlay(["2026-09", "2026-12"], "PA", DATES[-1])
        self.assertEqual(rows[0], ["BD", "2026-09", "2026-12"])
        bds = [r[0] for r in rows[1:]]
        self.assertEqual(bds, sorted(bds, reverse=True))
        sep = {r[0]: r[1] for r in rows[1:] if r[1] != ""}
        self.assertEqual(sorted(sep), [0, 1])  # 9/11 は取引最終日の1営業日前

    def test_convention_error(self):
        with self.assertRaisesRegex(ValueError, "PA/SA"):
            fut_udf.FutInvoiceHistory("XX", DATES[-1])


class AswInvoiceTableTest(_StoreTest):
    HEADER = ["contract", "futures price", "lseg delivery", "ctd override", "repo override"]

    def _table(self, *rows, reference=None):
        with self.store:
            return asw_invoice.price_table([self.HEADER, *rows], _market(DATES[-1]), self.store, reference)

    def _get(self, row, name):
        return row[asw_invoice.OUTPUT_HEADER.index(name)]

    def test_auto_ctd_and_close(self):
        out = self._table(["C1", 125.2, datetime(2026, 12, 21), None, None], [None] * 5)
        row = out[1]
        self.assertEqual(self._get(row, "message"), "")
        self.assertEqual(self._get(row, "contract month"), "2026-12")
        quotes = _quotes(DATES[-1])
        ctd = jf.cheapest(jf.basis_table(DEC, 125.2, DATES[-1], quotes, FIXINGS[date(2026, 9, 14)]))
        self.assertEqual(self._get(row, "ctd"), ctd.code)
        self.assertEqual(self._get(row, "repo"), FIXINGS[date(2026, 9, 14)])  # 評価日以前で直近のTONA
        inv = invoice_spread.invoice_spread(_market(DATES[-1]), DEC, 125.2, invoice_spread.ctd_quote(ctd))
        self.assertAlmostEqual(self._get(row, "implied yield"), inv.implied_yield, places=12)
        self.assertAlmostEqual(self._get(row, "mms pa"), inv.mms_pa, places=12)
        # 引けは朝バッチのDBの値(評価日以前で直近)
        settle, _, code, implied, pa, sa = self.store.fut_invoice()["2026-12"][DATES[-1]]
        self.assertEqual(self._get(row, "close date"), DATES[-1])
        self.assertEqual((self._get(row, "close settle"), self._get(row, "close ctd")), (settle, code))
        self.assertEqual(self._get(row, "close mms sa"), sa)
        self.assertEqual(out[2], [""] * len(asw_invoice.OUTPUT_HEADER))  # 空行

    def test_reference_of_ctd_maturity(self):
        seen = []

        def reference(maturity):
            seen.append(maturity)
            return reference_rate.ReferenceRate("7Y", 1.23, maturity)

        out = self._table(["C1", 125.2, None, None, None], ["C1", None, None, None, None], reference=reference)
        self.assertEqual(seen, [self._get(out[1], "maturity")])  # CTDの償還日、エラーの行は呼ばない
        self.assertEqual((self._get(out[1], "ref tenor"), self._get(out[1], "ref rate")), ("7Y", 1.23))
        self.assertEqual(self._get(out[2], "ref tenor"), "")
        self.assertEqual(self._get(self._table(["C1", 125.2, None, None, None])[1], "ref tenor"), "")  # 渡さなければ空

    def test_reference_close_is_same_tenor_on_last_db_date(self):
        # 評価日以前で直近の生レートの日(9/14)の、同じテナー(DBの表記 84M ではなく 7Y、24M → 2Y)
        self.store.save_quotes({
            date(2026, 9, 11): {"7Y": 1.10, "24M": 0.70},
            date(2026, 9, 14): {"7Y": 1.20, "24M": 0.80},
            date(2026, 9, 16): {"7Y": 9.99},  # 評価日より後は使わない
        })
        ref = lambda tenor: (lambda maturity: reference_rate.ReferenceRate(tenor, 1.23, maturity))  # noqa: E731
        self.assertEqual(self._get(self._table(["C1", 125.2, None, None, None], reference=ref("7Y"))[1], "ref close"), 1.20)
        self.assertEqual(self._get(self._table(["C1", 125.2, None, None, None], reference=ref("2Y"))[1], "ref close"), 0.80)
        self.assertEqual(self._get(self._table(["C1", 125.2, None, None, None], reference=ref("5Y"))[1], "ref close"), "")

    def test_reference_close_blank_without_db_quotes(self):
        out = self._table(["C1", 125.2, None, None, None],
                          reference=lambda m: reference_rate.ReferenceRate("7Y", 1.23, m))
        self.assertEqual((self._get(out[1], "ref rate"), self._get(out[1], "ref close")), (1.23, ""))
        self.assertEqual(self._get(out[1], "message"), "")

    def test_overrides(self):
        out = self._table(["2026-12", 125.2, None, "jb380", 0.5])
        row = out[1]
        self.assertEqual((self._get(row, "ctd"), self._get(row, "repo")), ("JB380", 0.5))

    def test_errors_stay_in_message(self):
        out = self._table(
            ["C1", 125.2, datetime(2027, 3, 23), None, None],  # LSEGの受渡日が違う限月
            ["C1", 125.2, None, "JL190", None],  # 受渡適格でない
            ["C1", None, None, None, None],  # 先物価格なし
        )
        self.assertIn("LSEGの受渡日", self._get(out[1], "message"))
        self.assertIn("受渡適格銘柄ではない", self._get(out[2], "message"))
        self.assertIn("先物価格", self._get(out[3], "message"))
        self.assertEqual(self._get(out[3], "close ctd"), self.store.fut_invoice()["2026-12"][DATES[-1]][2])


class FutFeedRowTest(unittest.TestCase):
    def test_row_shape(self):
        feed = DatasetFeed(Dataset("fut", "fut", (("C1", "JGBc1"), ("C2", "JGBc2"))))
        feed.on_refresh({"BID": 128.06, "ASK": 128.1, "CF_LAST": 128.1, "DELIV_DATE": "2026-12-21"}, "JGBc1")
        feed.on_refresh({"BID": None, "ASK": 127.4, "CF_LAST": 127.27, "DELIV_DATE": "2027-03-23"}, "JGBc2")
        self.assertEqual(feed.rows(), [
            ["C1", 128.06, 128.1, 128.1, datetime(2026, 12, 21)],
            ["C2", None, 127.4, 127.27, datetime(2027, 3, 23)],  # 片側の気配もそのまま
        ])


if __name__ == "__main__":
    unittest.main()
