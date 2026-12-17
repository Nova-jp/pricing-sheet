"""
PositionSheetのグリッドのピラーへのまとめ方(engine/position/pillars.py)のテスト。

- グリッドに無いテナーは按分せず、長さがそれ以上で一番短いピラーに全部(4M → 6M、15M → 18M、21M → 24M、
  O/N・1W → 1M)。いちばん長いピラーより先はいちばん長いピラー。合計は変わらない
- グリッドがカーブのラベルを全部含むなら、ラベルで引くのと同じ(今のPositionシートの34本の結果は変わらない)

実行方法:
    python -m unittest tests.test_position_pillars -v
"""

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.position import pillars  # noqa: E402

GRID = ["1M", "2M", "3M", "6M", "9M", "12M", "18M", "24M", "36M", "4Y", "5Y", "10Y", "40Y"]


class PillarsTest(unittest.TestCase):
    def test_display_label(self):
        cases = {"O/N": "1M", "1W": "1M", "1M": "1M", "4M": "6M", "5M": "6M", "7M": "9M", "10M": "12M",
                 "11M": "12M", "1Y": "12M", "15M": "18M", "1.5Y": "18M", "21M": "24M", "2Y": "24M", "3Y": "36M",
                 "6Y": "10Y", "50Y": "40Y", "6m": "6M"}
        for label, expected in cases.items():
            self.assertEqual(pillars.display_label(label, GRID), expected, label)
        with self.assertRaises(ValueError):
            pillars.display_label("x", GRID)

    def test_rebucket(self):
        values = {"o/n": 1.0, "1w": 2.0, "4m": 3.0, "6m": 4.0, "15m": 5.0, "21m": 6.0, "40y": 7.0}
        out = pillars.rebucket(values, GRID)
        self.assertEqual(out[GRID.index("1M")], 3.0)
        self.assertEqual(out[GRID.index("6M")], 7.0)
        self.assertEqual(out[GRID.index("18M")], 5.0)
        self.assertEqual(out[GRID.index("24M")], 6.0)
        self.assertEqual(out[GRID.index("40Y")], 7.0)
        self.assertAlmostEqual(sum(out), sum(values.values()))
        self.assertEqual(pillars.rebucket({}, GRID), [0.0] * len(GRID))
        self.assertEqual(pillars.rebucket(values, []), [])

    def test_same_as_lookup_when_grid_has_all_labels(self):
        grid = ["O/N", "1W", "1M", "4M", "15M", "2Y"]
        values = {"o/n": 1.0, "4m": 2.0, "2y": 3.0}
        self.assertEqual(pillars.rebucket(values, grid), [1.0, 0.0, 0.0, 2.0, 0.0, 3.0])


if __name__ == "__main__":
    unittest.main()
