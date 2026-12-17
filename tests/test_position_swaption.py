"""
PositionSheetの満期が近いスワップション(engine/position/swaptions.py)のテスト。

- 原資産のレート: パーで組んだフォワードスワップのレートで、その固定金利で組むとPVが0。固定受けのデルタの合計は
  日中の取引(trades.trade_risks)の想定元本1百万円の固定受けと同じ
- ピラーへの分け方: 合計は会社のデルタ・ガンマのまま、形はフォワードスワップのデルタと同じ比率。空欄の行は外さない

実行方法:
    python -m unittest tests.test_position_swaption -v
"""

import sys
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common.risk import price  # noqa: E402
from unittest import mock  # noqa: E402

from engine.common import udf_common  # noqa: E402
from engine.position import swaptions, trades, udf  # noqa: E402
from engine.position.pillars import rebucket  # noqa: E402
from tests.test_market_risk import _rt_range  # noqa: E402
from tests.test_position import FRIDAY, _curves  # noqa: E402

START, END = date(2027, 9, 28), date(2032, 9, 28)  # 1Y5Y


class SwaptionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.curves = _curves()

    def test_rate_rows(self):
        rows = swaptions.rate_rows(self.curves, [START, None, START, "x"], [END, None, date(2026, 1, 1), END])
        rate, rec_delta, message = rows[0]
        self.assertEqual(message, "")
        p = trades.trade_params(self.curves, trades.Trade(START, END, 1.0, "REC", rate))
        self.assertAlmostEqual(price(self.curves.base, p).pv, 0.0, places=9)  # パー
        ref = trades.trade_risks(self.curves, [trades.Trade(START, END, 1.0, "REC")])[0]
        self.assertAlmostEqual(rec_delta, sum(ref.deltas.values()), places=12)
        self.assertLess(rec_delta, 0)  # 固定受けは金利が上がると損
        self.assertEqual(rows[1], ["", "", ""])
        self.assertIn("EndDate", rows[2][2])
        self.assertIn("日付", rows[3][2])

    def test_pillar_split(self):
        ref = trades.trade_risks(self.curves, [trades.Trade(START, END, 1.0, "REC")])[0].deltas
        total = sum(ref.values())
        out = swaptions.pillar_split(self.curves, [START, START], [END, END], [-0.73, ""], [0.0008, 5.0])
        self.assertAlmostEqual(sum(v[0] for v in out.values()), -0.73, places=12)
        self.assertAlmostEqual(sum(v[1] for v in out.values()), 0.0008, places=12)  # 空欄の行は外さない
        for k, v in ref.items():
            self.assertAlmostEqual(out[k][0], -0.73 * v / total, delta=1e-6 * abs(v / total) + 1e-7)  # 形(バンプの誤差まで)
        # 開始日(1Y = テストのカーブでは12M)のピラーは逆の符号、終了日(6Y)のピラーに大きく載る
        self.assertGreater(out["12m"][0], 0.1)
        self.assertLess(out["6y"][0], -0.5)
        self.assertEqual(swaptions.pillar_split(self.curves, [START], [END], [""], [""]), {})

        # 満期が近い行の行使されたときのデルタ(SwaptionシートのQ列 = −売買 × Payer+1/Receiver−1 × 想定元本 ×
        # 固定受けのデルタ/百万円、ガンマ0)をピラーに分けると、原資産のスワップ(Payerの買い = 固定払い)のデルタそのもの
        notional = 5400.0
        rec_delta = swaptions.rate_rows(self.curves, [START], [END])[0][1]
        exercised = -1 * 1 * notional * rec_delta
        out = swaptions.pillar_split(self.curves, [START], [END], [exercised], [0])
        pay = trades.trade_risks(self.curves, [trades.Trade(START, END, notional, "PAY")])[0].deltas
        for k, v in pay.items():
            self.assertAlmostEqual(out[k][0], v, delta=1e-6 * abs(v) + 1e-6)
            self.assertEqual(out[k][1], 0.0)
        with self.assertRaises(ValueError):
            swaptions.pillar_split(self.curves, [START], [None], [1.0], [0.0])

    def test_unit_deltas(self):
        rows = swaptions.unit_deltas(self.curves, [START, None, START], [END, None, date(2026, 1, 1)])
        ref = trades.trade_risks(self.curves, [trades.Trade(START, END, 1.0, "REC")])[0].deltas
        self.assertEqual(set(rows[0]), set(ref))
        for k, v in ref.items():
            self.assertAlmostEqual(rows[0][k], v, places=12)
        self.assertIsNone(rows[1])
        self.assertIsInstance(rows[2], Exception)

    def test_udf_pillar_deltas(self):
        """UDFは見出し行 = ピラー、行ごとの1百万円・固定受けのデルタを、並びに無いテナーを長いほうにまとめて返す。"""
        grid = ["1M", "6M", "12M", "24M", "5Y", "10Y"]
        with mock.patch.object(udf_common, "_db_fixings", lambda: {}), \
                mock.patch.object(udf_common, "_today", lambda: FRIDAY):
            out = udf.PosSwaptionPillarDeltas([START, None], [END, None], grid, _rt_range(), FRIDAY)
        self.assertEqual(out[0], grid)
        ref = trades.trade_risks(self.curves, [trades.Trade(START, END, 1.0, "REC")])[0].deltas
        expected = rebucket(ref, grid)
        for a, b in zip(out[1], expected):
            self.assertAlmostEqual(a, b, places=12)
        self.assertAlmostEqual(sum(out[1]), sum(ref.values()), places=12)
        self.assertGreater(out[1][grid.index("12M")], 0)  # 開始日のピラーは逆の符号
        self.assertLess(out[1][grid.index("10Y")], -0.0004)  # 6Y の分(1百万円で約−0.0005)は 10Y にまとまる
        self.assertEqual(out[2], [""] * len(grid))


if __name__ == "__main__":
    unittest.main()
