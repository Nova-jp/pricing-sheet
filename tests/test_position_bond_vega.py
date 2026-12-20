"""
PositionSheetのボンドのベガの格子(engine/position/bond_vega.py)のテスト。

- 点ごとの重み: 補間したvol(option.bond.vol.interpolate)を格子の点ごとに動かした差分と一致する
  (満期の間・最も短い満期より短い・最も長い原資産より先)
- 格子: volの格子が平らなら重みの和は1で、暦日ベースの掛け目で割った値が載る(Σ セル × 掛け目 = ベガ)
- Positionの格子に無い原資産(8Y)は前後(7Y・10Y)に年数で分かれる
- 空欄の行は飛ばし、満期を過ぎた行はエラー

実行方法:
    python -m unittest tests.test_position_bond_vega -v
"""

import sys
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from engine.common.option import term  # noqa: E402
from engine.common.option.bond import vol  # noqa: E402
from engine.common.option.swaption import convert as swaption  # noqa: E402
from engine.position import bond_vega  # noqa: E402

BASE = date(2026, 12, 11)  # 金曜
EXPIRIES = ["1M", "3M", "6M", "1Y"]
TAILS = ["1Y", "5Y", "7Y", "10Y"]
SLOPED = [[f"{e}x{t}", 40.0 + 3 * i + 2 * j] for i, e in enumerate(EXPIRIES) for j, t in enumerate(TAILS)]
POS_EXPIRY = ["1W", "1M", "3M", "6M", "9M", "1Y", "2Y"]
POS_TAIL = ["6M", "1Y", "2Y", "5Y", "7Y", "10Y", "30Y"]


def _bumped(rows, label, h):
    return [[r[0], r[1] + h if r[0] == label else r[1]] for r in rows]


class WeightsTest(unittest.TestCase):
    def _check(self, days, years):
        vg = bond_vega.VolGrid(SLOPED, BASE)
        w = vg.weights(days, years)
        h = 1e-4
        for label, _ in SLOPED:
            up = vol.interpolate(vol.build_grid(_bumped(SLOPED, label, h), BASE), days, years)
            dn = vol.interpolate(vol.build_grid(_bumped(SLOPED, label, -h), BASE), days, years)
            e, t = label.upper().split("X")
            self.assertAlmostEqual(w.get((e, t), 0.0), (up - dn) / (2 * h), places=7, msg=label)

    def test_between_expiries(self):
        self._check(100.0, 6.3)

    def test_short_expiry_and_long_tail(self):
        self._check(5.0, 12.0)  # 1M より短い満期・10Y より先の原資産 → 1Mx10Y に全部
        w = bond_vega.VolGrid(SLOPED, BASE).weights(5.0, 12.0)
        self.assertEqual(w, {("1M", "10Y"): 1.0})

    def test_long_expiry(self):
        self._check(400.0, 3.0)


class GridTest(unittest.TestCase):
    FLAT = [[f"{e}x{t}", 50.0] for e in EXPIRIES for t in TAILS]

    def test_flat_grid_sums_to_vega_after_calendar_factor(self):
        te, mat = date(2027, 2, 15), date(2033, 6, 20)
        out = bond_vega.grid(self.FLAT, BASE, [te], [mat], [10.0], POS_EXPIRY, POS_TAIL)
        total = 0.0
        for e, row in zip(POS_EXPIRY, out):
            for x in row:
                if x != "":
                    total += x * swaption.calendar_factor(BASE, e, term.CONTINUOUS_MODE)
        self.assertAlmostEqual(total, 10.0, places=9)
        # 満期は1M・3Mの間、原資産(約6.3年)は5Y・7Yの間 → その4マスだけ
        filled = {(POS_EXPIRY[a], POS_TAIL[b]) for a, row in enumerate(out) for b, x in enumerate(row) if x != ""}
        self.assertEqual(filled, {("1M", "5Y"), ("1M", "7Y"), ("3M", "5Y"), ("3M", "7Y")})

    def test_tail_not_on_position_grid_is_split(self):
        rows = [["1Mx8Y", 50.0]]
        out = bond_vega.grid(rows, BASE, [date(2027, 1, 12)], [date(2035, 6, 20)], [3.0], POS_EXPIRY, POS_TAIL)
        f = swaption.calendar_factor(BASE, "1M", term.CONTINUOUS_MODE)
        r = POS_EXPIRY.index("1M")
        self.assertAlmostEqual(out[r][POS_TAIL.index("7Y")] * f, 3.0 * 2 / 3)
        self.assertAlmostEqual(out[r][POS_TAIL.index("10Y")] * f, 3.0 * 1 / 3)

    def test_blank_rows_skipped_and_empty_cells_blank(self):
        out = bond_vega.grid(self.FLAT, BASE, [None, date(2027, 2, 15)], [None, date(2033, 6, 20)], ["", ""],
                             POS_EXPIRY, POS_TAIL)
        self.assertTrue(all(x == "" for row in out for x in row))

    def test_expired_row_is_error(self):
        with self.assertRaises(ValueError):
            bond_vega.grid(self.FLAT, BASE, [date(2026, 12, 1)], [date(2033, 6, 20)], [1.0], POS_EXPIRY, POS_TAIL)


if __name__ == "__main__":
    unittest.main()
