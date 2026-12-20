"""
スワップションのATMノーマルvol(満期×原資産の格子)から、債券オプションのボラを補間する。

格子はフィード(live_feed.toml の "vol"。TraditionのATMプレミアムから計算した営業日ベースのノーマルvol、
bp/年 = bp/日×√252。engine/common/option/swaption/convert.py)で、LiveQuotes("vol") が返す行
[銘柄(例 1Mx10Y), RIC, 値, プレミアム] の銘柄と値(3列目)を使う。DBの [銘柄, 値] の行(PositionSheet)も読める。

■ 補間(ユーザーと決めた方式)
  - 軸: 満期 = 取引日→オプション満期、テナー = オプション満期→償還日(行使時点の債券の残存)。
    満期は残りの営業日数(engine/common/option/term.py。volと同じ数え方で、mode = ブックの TimeDecay。
    Continuous のライブは日中の残りも数える)。格子の点はスワップションの満期日(取引日+期間、
    休日なら翌営業日)までの営業日数。テナーは暦日/365(うるう日除き)。
  - テナー方向: 満期ごとに vol を線形補間。
  - 満期方向: 分散(σ²t)を線形補間。
  - 格子の外(1M未満の満期、30Y超の原資産等)は端の値で平らに延ばす(40年債の30Y超の部分も30Yの値。ユーザー了承)。
  - 値の無い点(#N/A・空欄・0以下)は使わない。満期の行に値が1つも無ければその満期を使わない。
bp/日への換算(ノーマルvol/√252)はExcelの数式で行う(ここはbp/年のまま返す)。
"""

import math
import re
from bisect import bisect_left
from datetime import date
from typing import Dict, Iterable, List, Sequence, Tuple

import QuantLib as ql

from engine.common.bond import NO_LEAP
from engine.common.option.swaption.convert import expiry_date
from engine.common.option.term import CONTINUOUS_MODE, When, as_date, remaining_days

_LABEL = re.compile(r"^\s*(\d+[MY])\s*X\s*(\d+[MY])\s*$", re.I)


def parse_label(label) -> Tuple[ql.Period, ql.Period]:
    """"1Mx10Y" → (満期, 原資産)。"""
    m = _LABEL.match(str(label))
    if not m:
        raise ValueError(f"満期x原資産の表記ではありません: {label!r}")
    return ql.Period(m.group(1).upper()), ql.Period(m.group(2).upper())


def _years(start: date, end: date) -> float:
    return NO_LEAP.dayCount(ql.Date.from_date(start), ql.Date.from_date(end)) / 365


def _expiry_days(when: When, period: ql.Period, mode: str = CONTINUOUS_MODE) -> float:
    """満期の点: スワップションの満期日までの残りの営業日数(オプション満期と同じ物差し)。"""
    return remaining_days(when, expiry_date(as_date(when), str(period)), mode=mode)


def _tenor_years(period: ql.Period) -> float:
    """原資産の点: 期間の年数(10Y=10、6M=0.5)。"""
    return period.length() / 12 if period.units() == ql.Months else float(period.length())


def _as_vol(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and math.isfinite(v) else None


def _linear(xs: Sequence[float], ys: Sequence[float], x: float) -> float:
    """線形補間、範囲外は端の値。xsは昇順。"""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_left(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _value(row: Sequence):
    """行のvol: [銘柄, 値] なら2列目、フィードの [銘柄, RIC, 値, プレミアム] なら3列目(最後の列はプレミアム)。"""
    return row[1] if len(row) == 2 else (row[2] if len(row) > 2 else None)


def build_grid(rows: Iterable[Sequence], trade_date: When,
               mode: str = CONTINUOUS_MODE) -> Dict[float, List[Tuple[float, float]]]:
    """[銘柄, 値] か [銘柄, RIC, 値, …] の行 → {満期までの営業日数: [(原資産の年数, vol)](原資産の昇順)}。
    vol は mode の数え方の日数で割った値であること(同じ mode で満期の点を数える)。"""
    grid: Dict[float, Dict[float, float]] = {}
    for row in rows:
        if not row or row[0] in (None, ""):
            continue
        vol = _as_vol(_value(row))
        if vol is None:
            continue
        expiry, tenor = parse_label(row[0])
        grid.setdefault(_expiry_days(trade_date, expiry, mode), {})[_tenor_years(tenor)] = vol
    return {t: sorted(points.items()) for t, points in grid.items() if points}


def interpolate(
    grid: Dict[float, List[Tuple[float, float]]], expiry_days: float, tenor_years: float,
) -> float:
    if not grid:
        raise ValueError("ボラの格子に値がありません(フィードの \"vol\" と live_feed.toml を確認してください)")
    expiries = sorted(grid)
    vols = []
    for t in expiries:
        tenors, values = zip(*grid[t])
        vols.append(_linear(tenors, values, tenor_years))
    if expiry_days <= expiries[0]:
        return vols[0]
    if expiry_days >= expiries[-1]:
        return vols[-1]
    variance = _linear(expiries, [v * v * t for v, t in zip(vols, expiries)], expiry_days)
    return math.sqrt(variance / expiry_days)


def bond_option_vol(rows: Iterable[Sequence], trade_date: When, expiry: date, maturity: date,
                    mode: str = CONTINUOUS_MODE) -> float:
    """取引日・オプション満期・債券の償還日 → 補間したノーマルvol(bp/年)。"""
    return grid_vol(build_grid(rows, trade_date, mode), trade_date, expiry, maturity, mode)


def grid_vol(
    grid: Dict[float, List[Tuple[float, float]]], trade_date: When, expiry: date, maturity: date,
    mode: str = CONTINUOUS_MODE,
) -> float:
    """作り済みの格子から補間する(表UDFは格子を表全体で1回だけ作る)。trade_date・mode は格子を作ったときと同じもの。
    満期日の当日(残り0)は一番短い満期の値(T = 0 のプレミアムはボラに依らないので、値は使われない)。"""
    days = remaining_days(trade_date, expiry, mode=mode)
    if days < 0:
        raise ValueError(f"満期 {expiry} を過ぎています(取引日 {as_date(trade_date)})")
    if maturity <= expiry:
        raise ValueError(f"償還日 {maturity} がオプション満期 {expiry} 以前です")
    return interpolate(grid, days, _years(expiry, maturity))
