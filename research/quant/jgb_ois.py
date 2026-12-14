"""国債とOISの比較: 代表年限の国債−OIS、銘柄ごとの国債−OIS(同じ残存)と、近くの銘柄との差。

基準はOIS(国債の需給と独立)。国債だけでカーブを引くと、新発や需給で締まった銘柄・特殊要因の銘柄にカーブが
引っ張られ、どれを外すかも恣意的になるので、国債のカーブは引かない(research/docs/jgb_curve.md)。

■ 利回りのそろえ方
  国債(JSDAの複利)は半年複利なので、年1回の複利に直してからOISのパー(年1回・ACT/365)と比べる。
  (1 + y/2)^2 − 1。残存の数え方の違い(国債は受渡日T+1起点、OISはスポット日T+2起点)は無視する(1日分)。

■ 銘柄ごと
  国債−OIS(bp) = 銘柄の年1回複利 − 残存年数でのOISのパー(年限の表を直線補間)。
  近くの銘柄との差(bp) = その銘柄の国債−OIS − 残存の近い銘柄(前後 NEIGHBORS 本ずつ、自身を除く)の国債−OISの平均。
  プラス=近くより利回りが高い=割安。
"""

from __future__ import annotations

from typing import Mapping, Sequence

from research.quant.jgb_tenor import REPRESENTATIVE

# 銘柄ごとの比較に使う種類(GX債・短期国債・物価連動は除く)。4年・6年は昔の利付債
BOND_KINDS: Sequence[str] = ("2Y", "4Y", "5Y", "6Y", "10Y", "20Y", "30Y", "40Y")
MIN_YEARS = 1.0
NEIGHBORS = 2
# 銘柄の残存に合わせるためのOISのパーの年限(年)。両端を含めて直線補間する
OIS_GRID: Sequence[float] = (1, 1.5, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 35, 40)


def annual(semi_pct):
    """半年複利(%) → 年1回の複利(%)。スカラーでも pandas でもよい。"""
    y = semi_pct / 100.0
    return ((1.0 + y / 2.0) ** 2 - 1.0) * 100.0


def tenor_spread(jgb, ois_par, tenors: Mapping[str, float] = REPRESENTATIVE):
    """代表年限の国債−OIS(bp)。jgb は jgb_tenor.panel(列=種類)、ois_par は swap_panel.panel(列=年限の表記)。"""
    import pandas as pd

    from research.quant.swap_panel import tenor_label

    out = {k: (annual(jgb[k]) - ois_par[tenor_label(t)]) * 100.0
           for k, t in tenors.items() if k in jgb.columns and tenor_label(t) in ois_par.columns}
    return pd.DataFrame(out).dropna(how="all")


def bond_spreads(con, ois_par, start=None, end=None, kinds: Sequence[str] = BOND_KINDS,
                 min_years: float = MIN_YEARS):
    """銘柄ごとの国債−OIS(bp)。1行=1日・1銘柄(date, bond_code, kind, years, spread)。
    con は neon.db、ois_par は OIS_GRID の年限の swap_panel.panel(PAR)。OISの無い日は出さない。"""
    import numpy as np
    import pandas as pd

    from research.quant.swap_panel import tenor_label

    marks = ",".join("?" * len(kinds))
    sql = (f"SELECT c.trade_date, c.bond_code, b.kind, b.maturity_date, c.compound_yield FROM closes c "
           f"JOIN bonds b ON b.bond_code = c.bond_code WHERE c.compound_yield IS NOT NULL AND b.kind IN ({marks})")
    args = list(kinds)
    if start:
        sql += " AND c.trade_date >= ?"; args.append(str(start))
    if end:
        sql += " AND c.trade_date <= ?"; args.append(str(end))
    q = pd.read_sql(sql, con, params=args, parse_dates=["trade_date", "maturity_date"])
    q = q.rename(columns={"trade_date": "date"})
    q["years"] = (q.maturity_date - q.date).dt.days / 365.0
    q = q[q.years >= min_years]

    grid = np.array([float(t) for t in OIS_GRID])
    cols = [tenor_label(t) for t in OIS_GRID]
    curves = ois_par[cols].dropna()
    q = q[q.date.isin(curves.index)]
    ois = np.empty(len(q))
    for d, idx in q.groupby("date").indices.items():
        ois[idx] = np.interp(q.years.to_numpy()[idx], grid, curves.loc[d].to_numpy())
    q["spread"] = (annual(q.compound_yield).to_numpy() - ois) * 100.0
    return q[["date", "bond_code", "kind", "years", "spread"]].reset_index(drop=True)


def neighbor_gap(spreads, neighbors: int = NEIGHBORS):
    """bond_spreads の表に、近くの銘柄との差(gap、bp)の列を足して返す。日ごとに残存で並べ、前後 neighbors 本ずつ
    (端では片側だけ)の国債−OISの平均を引く。"""
    import numpy as np

    out = spreads.sort_values(["date", "years"]).reset_index(drop=True)
    gap = np.full(len(out), np.nan)
    for _, idx in out.groupby("date").indices.items():
        s = out.spread.to_numpy()[idx]
        for i in range(len(s)):
            near = np.r_[s[max(0, i - neighbors):i], s[i + 1:i + 1 + neighbors]]
            if len(near):
                gap[idx[i]] = s[i] - near.mean()
    out["gap"] = gap
    return out


def wide(frame, value: str = "gap"):
    """1行=1日・1銘柄の表 → 日付×銘柄の表。"""
    return frame.pivot(index="date", columns="bond_code", values=value)

