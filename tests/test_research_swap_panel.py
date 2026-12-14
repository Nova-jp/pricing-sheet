"""
分析の固定年限の系列(research.curves.swap_panel)のテスト。

実行方法:
    python -m unittest tests.test_research_swap_panel -v
    (LSEGのデータには依存しない。合成レートを日ごとに平行シフトしてブートストラップし、一時DBに保存したカーブで、
     気配の年限のパーが入力に戻ること・パーの日次変化がシフトの差になること・ゼロとフォワードの整合・
     年限の測り方(スポット日からACT/365Fの暦日)を確かめる。表・PCAは pandas がある環境(私用PCの分析用)だけ)
"""

import importlib.util
import math
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common.curve import spot_date_for  # noqa: E402
from engine.common.historical_store import HistoricalStore, discount_grid  # noqa: E402
from research.curves import swap_panel as sp  # noqa: E402
from tests.test_curve_repricing import SPOT_RATES  # noqa: E402
from tests.test_swaption_forward import BootstrapSource  # noqa: E402

DATES = [date(2026, 9, 24), date(2026, 9, 25), date(2026, 9, 28), date(2026, 9, 29)]  # 土日をまたぐ
SHIFT_BP = {d: s for d, s in zip(DATES, [0.0, 3.0, -2.0, 5.0])}
TENORS = (1, 2, 5, 10, 20, 30, 40)  # すべて気配のある年限
HAS_PANDAS = importlib.util.find_spec("pandas") is not None


def _quote(years: int) -> float:
    return SPOT_RATES[f"{years * 12}M"] if f"{years * 12}M" in SPOT_RATES else SPOT_RATES[f"{years}Y"]


class SwapPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = HistoricalStore(Path(cls.tmp.name) / "historical.db")
        source = BootstrapSource(SHIFT_BP)
        for d in DATES:
            boot = source.load(d)
            cls.store.save_curve(d, "convex_monotone", "hash", boot.used_tenors, [], discount_grid(boot.curve, d))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_par_reprices_quotes(self):
        for d in DATES:
            par = sp.day_values(self.store, d, TENORS, (sp.PAR,))[sp.PAR]
            for t in TENORS:
                self.assertAlmostEqual(par[sp.tenor_label(t)], _quote(t) + SHIFT_BP[d] / 100.0, delta=1e-8, msg=(d, t))

    def test_zero_and_forward_consistent(self):
        """ゼロ×年数 = 区間フォワード×区間の年数 の和(同じDFから作るので一致する)。"""
        v = sp.day_values(self.store, DATES[0], TENORS, (sp.ZERO, sp.FWD))
        spot = spot_date_for(DATES[0])
        acc = 0.0
        edges = (0, *TENORS)
        for t1, t2 in zip(edges[:-1], edges[1:]):
            d1 = spot if t1 == 0 else sp.point_date(spot, t1)
            acc += v[sp.FWD][sp.fwd_label(t1, t2)] * (sp.point_date(spot, t2) - d1).days / 365.0
            self.assertAlmostEqual(acc, v[sp.ZERO][sp.tenor_label(t2)] * t2, places=10)

    def test_point_date_is_calendar_days_from_spot(self):
        spot = date(2026, 9, 30)
        self.assertEqual(sp.point_date(spot, 1), spot + timedelta(days=365))
        self.assertEqual(sp.point_date(spot, 0.5), spot + timedelta(days=182))  # 182.5 → 偶数丸め
        self.assertEqual(sp.point_date(spot, 10), spot + timedelta(days=3650))

    def test_zero_matches_discount_factor(self):
        d = DATES[1]
        stored = self.store.load(d)
        spot = spot_date_for(d)
        zero = sp.day_values(self.store, d, (7,), (sp.ZERO,))[sp.ZERO]["7Y"]
        end = sp.point_date(spot, 7)
        import QuantLib as ql
        ratio = stored.curve.discount(ql.Date.from_date(end)) / stored.curve.discount(ql.Date.from_date(spot))
        self.assertAlmostEqual(zero, -math.log(ratio) / ((end - spot).days / 365.0) * 100.0, places=12)

    def test_invalid_input(self):
        with self.assertRaises(ValueError):
            sp.day_values(self.store, DATES[0], (5, 2))  # 昇順でない
        with self.assertRaises(ValueError):
            sp.day_values(self.store, DATES[0], (0, 2))
        with self.assertRaises(ValueError):
            sp.day_values(self.store, DATES[0], (2,), ("bad",))
        with self.assertRaises(ValueError):
            sp.day_values(self.store, DATES[0], (1.1,), (sp.PAR,))  # 月に割り切れない
        with self.assertRaises(ValueError):
            sp.day_values(self.store, date(2026, 9, 30), (2,))  # カーブの無い日

    @unittest.skipUnless(HAS_PANDAS, "pandas が無い環境(会社PC)では表・PCAを確かめない")
    def test_panel_changes_and_pca(self):
        frame = sp.panel(self.store, TENORS, sp.PAR)
        self.assertEqual([d.date() for d in frame.index], DATES)
        self.assertEqual(list(frame.columns), [sp.tenor_label(t) for t in TENORS])
        changes = sp.daily_changes_bp(frame)
        for i in range(1, len(DATES)):
            expected = SHIFT_BP[DATES[i]] - SHIFT_BP[DATES[i - 1]]
            for value in changes.iloc[i - 1]:
                self.assertAlmostEqual(value, expected, places=6)
        # 平行シフトだけなので第1主成分が全部(すべての年限で同符号・同じ大きさ)
        ratio, loadings, scores = sp.pca(changes, 2)
        self.assertAlmostEqual(ratio["PC1"], 1.0, places=8)
        for value in loadings["PC1"]:
            self.assertAlmostEqual(value, 1.0 / math.sqrt(len(TENORS)), places=6)
        self.assertEqual(scores.shape, (len(DATES) - 1, 2))

    @unittest.skipUnless(HAS_PANDAS, "pandas が無い環境(会社PC)では表を確かめない")
    def test_panel_date_range(self):
        frame = sp.panel(self.store, (1, 2), sp.ZERO, start=DATES[1], end=DATES[2])
        self.assertEqual([d.date() for d in frame.index], DATES[1:3])


if __name__ == "__main__":
    unittest.main()
