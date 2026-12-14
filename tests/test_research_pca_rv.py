"""
ローリングPCAのずれ(research.quant.pca_rv)と、国債−OIS(research.quant.jgb_ois)のテスト。

実行方法:
    python -m unittest tests.test_research_pca_rv -v
    (合成データ。ローリングPCAが先読みせず、ファクターで説明できない動きを残差に出すこと。
     国債−OISが半年複利を年1回に直してOISの年限の表を残存で補間すること、近くの銘柄との差が1銘柄だけの
     ずれを拾うこと。pandas が無い環境(会社PC)ではskip)
"""

import importlib.util
import sqlite3
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

HAS_PANDAS = importlib.util.find_spec("pandas") is not None


@unittest.skipUnless(HAS_PANDAS, "pandas が無い環境ではskip")
class PcaResidualTest(unittest.TestCase):
    def test_residual_catches_unexplained_move(self):
        import numpy as np
        import pandas as pd

        from research.quant import pca_rv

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


@unittest.skipUnless(HAS_PANDAS, "pandas が無い環境ではskip")
class JgbOisTest(unittest.TestCase):
    def setUp(self):
        import pandas as pd

        from research.quant import jgb_ois as jo
        from research.quant.swap_panel import tenor_label

        self.jo = jo
        # OISのパー: 1.0% + 0.05%×年数(直線なので補間で厳密に戻る)
        cols = {tenor_label(t): [1.0 + 0.05 * t] for t in jo.OIS_GRID}
        self.ois = pd.DataFrame(cols, index=pd.DatetimeIndex(["2026-12-11"], name="date"))
        con = sqlite3.connect(":memory:")
        con.executescript("CREATE TABLE bonds (bond_code TEXT, kind TEXT, maturity_date TEXT);"
                          "CREATE TABLE closes (trade_date TEXT, bond_code TEXT, compound_yield REAL);")
        # 年1回複利で「OIS + 20bp」になる半年複利の利回りを付ける。B5だけ +10bp 高くする。短期・GXは除かれる
        for i, (code, kind, mat) in enumerate([("B1", "5Y", "2028-12-11"), ("B2", "5Y", "2030-12-11"),
                                               ("B3", "10Y", "2032-12-10"), ("B4", "10Y", "2034-12-10"),
                                               ("B5", "10Y", "2036-12-09"), ("B6", "20Y", "2038-12-09"),
                                               ("B7", "20Y", "2040-12-08"), ("S", "2Y", "2027-06-11"),
                                               ("G", "GX10Y", "2033-12-10")]):
            years = (pd.Timestamp(mat) - pd.Timestamp("2026-12-11")).days / 365.0
            ann = 1.0 + 0.05 * years + 0.20 + (0.10 if code == "B5" else 0.0)
            semi = (((1 + ann / 100) ** 0.5) - 1) * 2 * 100
            con.execute("INSERT INTO bonds VALUES (?,?,?)", (code, kind, mat))
            con.execute("INSERT INTO closes VALUES ('2026-12-11',?,?)", (code, semi))
        self.con = con

    def test_annual(self):
        self.assertAlmostEqual(self.jo.annual(2.0), 2.01, places=12)

    def test_bond_spreads_and_gap(self):
        s = self.jo.neighbor_gap(self.jo.bond_spreads(self.con, self.ois)).set_index("bond_code")
        self.assertNotIn("S", s.index)  # 残存1年未満
        self.assertNotIn("G", s.index)  # GX債
        self.assertAlmostEqual(s.loc["B1", "spread"], 20.0, places=6)
        self.assertAlmostEqual(s.loc["B5", "spread"], 30.0, places=6)
        self.assertAlmostEqual(s.loc["B5", "gap"], 10.0, places=6)  # 前後2本ずつは +20bp
        self.assertAlmostEqual(s.loc["B1", "gap"], 0.0, places=6)  # 端は片側だけ(B2・B3)
        self.assertAlmostEqual(s.loc["B3", "gap"], -2.5, places=6)  # 近くにB5が入ると低く見える

    def test_tenor_spread(self):
        import pandas as pd

        jgb = pd.DataFrame({"10Y": [2.0]}, index=self.ois.index)
        ois = pd.DataFrame({"9.25Y": [1.5]}, index=self.ois.index)
        self.assertAlmostEqual(self.jo.tenor_spread(jgb, ois).loc["2026-12-11", "10Y"], 51.0, places=9)
