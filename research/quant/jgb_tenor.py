"""国債の種類ごとの代表年限の利回り(新発を外した既発2本の内挿)。決まりと理由は research/docs/jgb_curve.md。

■ 決まり
  1. 種類ごとに、最新の回号と同じ償還日の銘柄(新発の枠)を全部外す。利率を変えるための新しい回号は前の回号と
     同じ償還日になるので、回号ではなく償還日の枠で数える。
  2. 手前の枠を、代表年限 T をはさむところまでさかのぼる(最大 MAX_SLOTS 枠)。
  3. はさむ隣どうしの2枠を残存年数で按分する(複利利回りの直線補間)。外挿はしない(はさめない日は None)。
  枠の値は、その枠の銘柄のうちその日に値のあるものの複利利回りの平均。残存は受渡日(T+1)起点の ACT/365。
  2本は残存年数だけで決まるので、新発が出ても替わらない(機械的な跳ねが入らない)。

■ データ
  neon.db の closes(JSDA の平均値の複利)・bonds・auction(初回入札日=新発として扱い始める日)。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Mapping, Optional, Sequence

from engine.common.bond import settlement_date

# 種類 → 代表年限(年)。全日はさめて、月で割り切れる(OISのパーも同じ年限で出せる)年限
REPRESENTATIVE: Dict[str, float] = {"2Y": 1.75, "5Y": 4.25, "10Y": 9.25, "20Y": 19.25, "30Y": 29.25, "40Y": 37.5}
MAX_SLOTS = 4  # さかのぼる枠の最大(2年は4枠要る。他は3枠で足りる)


@dataclass(frozen=True)
class Bond:
    code: str
    kind: str
    series: int
    maturity: date
    first_auction: date  # 初回入札日。この日から新発として扱う


@dataclass(frozen=True)
class TenorYield:
    kind: str
    tenor: float
    value: float  # 複利利回り(%)
    short: date  # はさむ2枠の短い方の償還日
    long: date  # 長い方の償還日
    weight_long: float  # 長い方の重み(0〜1)


def _years(settle: date, maturity: date) -> float:
    return (maturity - settle).days / 365.0


def prior_slots(bonds: Sequence[Bond], trade_date: date) -> List[date]:
    """新発の枠を除いた償還日の枠(新しい順=長い順)。bonds は1つの種類の銘柄。"""
    live = [b for b in bonds if b.first_auction <= trade_date and b.maturity > trade_date]
    if not live:
        return []
    newest = max(live, key=lambda b: b.series).maturity
    return sorted({b.maturity for b in live if b.maturity < newest}, reverse=True)


def _slot_yield(bonds: Sequence[Bond], maturity: date, yields: Mapping[str, float]) -> Optional[float]:
    values = [yields[b.code] for b in bonds if b.maturity == maturity and yields.get(b.code) is not None]
    return sum(values) / len(values) if values else None


def tenor_yield(trade_date: date, bonds: Sequence[Bond], yields: Mapping[str, float], tenor: float,
                max_slots: int = MAX_SLOTS) -> Optional[TenorYield]:
    """1日・1種類の代表年限の利回り。yields は {銘柄コード: 複利(%)}。はさめない・値が無いときは None。"""
    settle = settlement_date(trade_date, 1)
    slots = prior_slots(bonds, trade_date)[:max_slots]
    for longer, shorter in zip(slots, slots[1:]):
        t_long, t_short = _years(settle, longer), _years(settle, shorter)
        if not t_short <= tenor <= t_long:
            continue
        y_long, y_short = _slot_yield(bonds, longer, yields), _slot_yield(bonds, shorter, yields)
        if y_long is None or y_short is None:
            return None
        w = (tenor - t_short) / (t_long - t_short)
        return TenorYield(bonds[0].kind, tenor, y_short + w * (y_long - y_short), shorter, longer, w)
    return None


# ---------------------------------------------------------------- neon.db から

def load_bonds(con, kinds: Sequence[str] = tuple(REPRESENTATIVE)) -> Dict[str, List[Bond]]:
    """neon.db の bonds・auction → {種類: [Bond]}。入札の記録が無い銘柄は除く。"""
    marks = ",".join("?" * len(kinds))
    sql = (f"SELECT b.bond_code, b.kind, b.series, b.maturity_date, min(a.auction_date) FROM bonds b "
           f"JOIN auction a ON a.bond_code = b.bond_code WHERE b.kind IN ({marks}) GROUP BY b.bond_code")
    out: Dict[str, List[Bond]] = {k: [] for k in kinds}
    for code, kind, series, mat, first in con.execute(sql, list(kinds)):
        out[kind].append(Bond(code, kind, int(series), date.fromisoformat(mat), date.fromisoformat(first)))
    return out


def load_yields(con, start: Optional[date] = None, end: Optional[date] = None) -> Dict[date, Dict[str, float]]:
    """neon.db の closes → {取引日: {銘柄コード: 複利(%)}}。"""
    sql = "SELECT trade_date, bond_code, compound_yield FROM closes WHERE compound_yield IS NOT NULL"
    args = []
    if start:
        sql += " AND trade_date >= ?"; args.append(start.isoformat())
    if end:
        sql += " AND trade_date <= ?"; args.append(end.isoformat())
    out: Dict[date, Dict[str, float]] = {}
    for d, code, y in con.execute(sql, args):
        out.setdefault(date.fromisoformat(d), {})[code] = y
    return out


def panel(con, start: Optional[date] = None, end: Optional[date] = None,
          tenors: Mapping[str, float] = REPRESENTATIVE, detail: bool = False):
    """日付×種類の表(pandas.DataFrame、%)。列は種類(値は代表年限 tenors[種類] の利回り)。
    detail=True なら1行=1日・1種類で、はさんだ2枠の償還日と重みも返す。"""
    import pandas as pd

    bonds = load_bonds(con, tuple(tenors))
    rows = []
    for d, ys in sorted(load_yields(con, start, end).items()):
        for kind, t in tenors.items():
            r = tenor_yield(d, bonds[kind], ys, t) if bonds[kind] else None
            if r is not None:
                rows.append({"date": d, "kind": kind, "tenor": t, "value": r.value, "short": r.short,
                             "long": r.long, "weight_long": r.weight_long})
    frame = pd.DataFrame(rows, columns=["date", "kind", "tenor", "value", "short", "long", "weight_long"])
    frame["date"] = pd.to_datetime(frame["date"])
    if detail:
        return frame
    wide = frame.pivot(index="date", columns="kind", values="value")
    return wide.reindex(columns=[k for k in tenors if k in wide.columns])
