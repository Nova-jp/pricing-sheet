"""
国債のカーブのフィット(research.curves.jgb_fit)と、ローリングPCAのずれ(research.models.pca_rv)のテスト。

実行方法:
    python -m unittest tests.test_research_jgb_fit -v
    (合成データ。既知の割引関数で付けた価格からカーブが戻ること、1銘柄だけ安くするとその銘柄のずれが
     プラス(割安)に出ること、ローリングPCAが先読みせず、ファクターで説明できない動きを残差に出すことを確かめる。
     scipy・pandas が無い環境(会社PC)ではskip)
"""

import importlib.util
import math
import sys
import unittest
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

HAS_SCIPY = importlib.util.find_spec("scipy") is not None
HAS_PANDAS = importlib.util.find_spec("pandas") is not None
TRADE = date(2026, 12, 11)


def _zero(t):  # 連続複利ゼロ(小数)。右上がり
    return 0.01 + 0.02 * (1 - math.exp(-t / 8))


@unittest.skipUnless(HAS_SCIPY, "scipy が無い環境ではskip")
class JgbFitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from engine.common.bond import Jgb, accrued_interest, coupon_dates, settlement_date
        from research.curves import jgb_fit as jf

        cls.jf = jf
        settle = settlement_date(TRADE, 1)
        cls.quotes = []
        for i, (years, cpn) in enumerate([(y, 0.5 + 0.1 * (k % 5)) for k, y in enumerate(range(2, 41))]):
            for extra, c in ((0, cpn), (0, cpn + 0.8)):  # 同じ償還日で利率が違う2銘柄
                mat = date(TRADE.year + years, 3 if i % 2 else 9, 20)
                bond = Jgb(c, mat)
                ds = coupon_dates(bond, settle, mat)
                dirty = sum(c / 2 * math.exp(-_zero(t) * t) for t in [(d - settle).days / 365 for d in ds])
                tm = (mat - settle).days / 365
                dirty += 100 * math.exp(-_zero(tm) * tm)
                code = f"{len(cls.quotes):05d}0067"
                cls.quotes.append(jf.BondQuote(code, c, mat, dirty - accrued_interest(bond, settle)))
        cls.fit = jf.fit_day(TRADE, cls.quotes)

    def test_recovers_curve(self):
        for t in (3.0, 7.0, 10.0, 20.0, 30.0):
            self.assertAlmostEqual(self.fit.zero([t])[0], _zero(t) * 100, delta=0.003, msg=t)  # 0.3bp以内
        self.assertLess(self.fit.rmse_bp, 0.5)

    def test_cheap_bond_has_positive_residual(self):
        quotes = list(self.quotes)
        target = quotes[30]
        quotes[30] = self.jf.BondQuote(target.code, target.coupon, target.maturity, target.clean - 0.5)  # 安くする
        fit = self.jf.fit_day(TRADE, quotes)
        self.assertGreater(fit.residual_bp[target.code], 3.0)
        others = [abs(v) for k, v in fit.residual_bp.items() if k != target.code]
        self.assertLess(max(others), fit.residual_bp[target.code])

    def test_excludes_short_and_gx(self):
        jf = self.jf
        short = jf.BondQuote("999990067", 0.1, date(2027, 6, 20), 99.9)
        gx = jf.BondQuote("999990057", 0.5, date(2033, 6, 20), 99.0)
        fit = jf.fit_day(TRADE, [*self.quotes, short, gx])
        self.assertNotIn(short.code, fit.used)
        self.assertNotIn(gx.code, fit.used)


@unittest.skipUnless(HAS_PANDAS, "pandas が無い環境ではskip")
class PcaResidualTest(unittest.TestCase):
    def test_residual_catches_unexplained_move(self):
        import numpy as np
        import pandas as pd

        from research.models import pca_rv

        rng = np.random.default_rng(0)
        n, m = 400, 8
        x = np.linspace(-1, 1, m)
        f = rng.normal(size=(n, 2)).cumsum(axis=0) * 0.02
        lev = 1.0 + f[:, :1] + f[:, 1:2] * x + rng.normal(scale=0.0005, size=(n, m))
        lev[-1, 4] += 0.05  # 最後の日だけ5年目の1点を5bp動かす(2ファクターでは説明できない)
        idx = pd.bdate_range("2024-01-01", periods=n)
        res, z, ratio = pca_rv.rolling_residuals(pd.DataFrame(lev, idx, [f"T{i}" for i in range(m)]), window=250, k=2)
        self.assertEqual(int(np.nanargmax(np.abs(z.iloc[-1].to_numpy()))), 4)
        self.assertGreater(res.iloc[-1, 4], 3.0)
        self.assertTrue(res.iloc[:250].isna().all().all())  # 窓が埋まるまでは出さない


if __name__ == "__main__":
    unittest.main()
