"""OIS(TONA)の固定年限の系列: 日ごとの保存カーブ → 年限を固定したゼロ・フォワード・パーの表。

■ 年限の測り方(固定年限化)
  起点は各日のスポット日(評価日のT+2、engine.common.curve.spot_date_for)。年限 t 年の点は
  スポット日 + round(365 t) 暦日、年数は ACT/365F(暦日数/365)。営業日数ではなく暦日で測るので、
  週末・祝日をまたいでも年限の長さは変わらない(カーブの保存と同じく暦日基準)。
  - zero: スポット日から t 年までの連続複利ゼロ(ACT/365F)。-ln(DF(T)/DF(spot)) / t
  - fwd:  t1→t2 の連続複利フォワード。(ln DF(T1) - ln DF(T2)) / (t2 - t1)
  - par:  スポット起算・年限 t のOISのパーレート(標準の規約 terms.STANDARD、QuantLibの par_rate)。
          満期日は気配と同じくModified Followingで調整されるので、日々の長さは数日ぶれる(気配と同じもの)。
  値はすべて%。

■ カーブは engine/common の保存カーブ(HistoricalStore.load)をそのまま使う
  引き方はブック(PricingSheet等)と同じものになる。ここでブートストラップし直さない。
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import QuantLib as ql

from engine.common.curve import spot_date_for
from engine.common.historical_store import GRID_DAYS, HistoricalStore
from engine.common.market_data import Market
from engine.common.swap_pricer import par_rate
from engine.common.terms import STANDARD, SwapTerms

ZERO = "zero"
FWD = "fwd"
PAR = "par"
MEASURES = (ZERO, FWD, PAR)

# 既定の年限(年)。気配のある主な年限。
DEFAULT_TENORS: Tuple[float, ...] = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40)

_PAR_MARGIN_DAYS = 10  # パーの満期日の休日調整で伸びる分(カーブを読む範囲の余裕)


def tenor_label(years: float) -> str:
    """1 → '1Y'、0.5 → '0.5Y'。"""
    return f"{years:g}Y"


def point_date(spot: date, years: float) -> date:
    """スポット日から years 年(ACT/365F の暦日)の日付。"""
    return spot + timedelta(days=int(round(365.0 * years)))


def _year_fraction(start: date, end: date) -> float:
    return (end - start).days / 365.0


def _df(curve: ql.YieldTermStructureHandle, d: date) -> float:
    return curve.discount(ql.Date.from_date(d))


def _fwd_pairs(tenors: Sequence[float]) -> List[Tuple[float, float]]:
    """フォワードの区間: 隣り合う年限(先頭は0→最初の年限)。"""
    edges = [0.0, *tenors]
    return list(zip(edges[:-1], edges[1:]))


def fwd_label(t1: float, t2: float) -> str:
    """区間 t1→t2 の表記。'5Y10Y' は5年後から5年(t1=5, t2=10)。"""
    return f"{t1:g}Y{t2 - t1:g}Y"


def _check_tenors(tenors: Sequence[float]) -> Tuple[float, ...]:
    ts = tuple(float(t) for t in tenors)
    if not ts or any(t <= 0 for t in ts) or list(ts) != sorted(set(ts)):
        raise ValueError(f"年限は正の値を昇順・重複なしで指定してください: {tenors}")
    return ts


def day_values(
    store: HistoricalStore, as_of_date: date, tenors: Sequence[float], measures: Iterable[str] = MEASURES,
) -> Dict[str, Dict[str, float]]:
    """1日分。{measure: {表記: %}}。fwd の表記は fwd_label(隣り合う年限の区間)。"""
    ts = _check_tenors(tenors)
    measures = tuple(measures)
    unknown = [m for m in measures if m not in MEASURES]
    if unknown:
        raise ValueError(f"知らない種類です: {unknown}(使えるのは {MEASURES})")

    spot = spot_date_for(as_of_date)
    # パーの満期は暦の年(うるう日を含む)なので 366日/年で見積もる
    last = spot + timedelta(days=math.ceil(366.0 * ts[-1]) + _PAR_MARGIN_DAYS)
    until = min(last, as_of_date + timedelta(days=GRID_DAYS - 1))
    stored = store.load(as_of_date, until=until)
    curve = stored.curve
    df_spot = _df(curve, spot)

    out: Dict[str, Dict[str, float]] = {}
    if ZERO in measures or FWD in measures:
        ln_df = {0.0: 0.0}
        for t in ts:
            d = point_date(spot, t)
            ln_df[t] = math.log(_df(curve, d) / df_spot)
        if ZERO in measures:
            out[ZERO] = {
                tenor_label(t): -ln_df[t] / _year_fraction(spot, point_date(spot, t)) * 100.0 for t in ts
            }
        if FWD in measures:
            out[FWD] = {}
            for t1, t2 in _fwd_pairs(ts):
                d1 = spot if t1 == 0 else point_date(spot, t1)
                tau = _year_fraction(d1, point_date(spot, t2))
                out[FWD][fwd_label(t1, t2)] = (ln_df[t1] - ln_df[t2]) / tau * 100.0
    if PAR in measures:
        market = Market(valuation_date=as_of_date, curve=curve, index=stored.index)
        out[PAR] = {
            tenor_label(t): par_rate(market, SwapTerms(start=spot, convention=STANDARD, tenor=_ql_tenor(t))).target_fixrate
            for t in ts
        }
    return out


def _ql_tenor(years: float) -> str:
    """パーの年限の表記(整数年は 'NY'、それ以外は月 'NM')。月に割り切れない年限はエラー。"""
    months = years * 12.0
    if abs(months - round(months)) > 1e-9:
        raise ValueError(f"パーの年限は月単位にしてください: {years}年")
    months = int(round(months))
    return f"{months // 12}Y" if months % 12 == 0 else f"{months}M"


def panel(
    store: HistoricalStore,
    tenors: Sequence[float] = DEFAULT_TENORS,
    measure: str = ZERO,
    start: Optional[date] = None,
    end: Optional[date] = None,
):
    """日付×年限の表(pandas.DataFrame、%)。保存カーブのある日だけ。行=日付(昇順)、列=表記。"""
    import pandas as pd

    if measure not in MEASURES:
        raise ValueError(f"知らない種類です: {measure}(使えるのは {MEASURES})")
    days = [d for d in store.dates() if (start is None or d >= start) and (end is None or d <= end)]
    rows = {d: day_values(store, d, tenors, (measure,))[measure] for d in days}
    frame = pd.DataFrame.from_dict(rows, orient="index")
    frame.index = pd.DatetimeIndex(frame.index, name="date")
    return frame


def daily_changes_bp(frame):
    """隣り合う保存日の差(bp)。保存日の間に営業日の欠けがあっても、そのまま隣どうしの差を取る
    (欠けの多い期間を除くかは使う側で決める)。"""
    return frame.diff().iloc[1:] * 100.0


def pca(changes_bp, n_components: int = 3):
    """日次変化(bp)の主成分。engine.common.pca.principal_components(符号の向きもブックと同じ)を使う。

    返り値: (固有値の寄与率 Series, 主成分ベクトル DataFrame[年限×PC], 得点 DataFrame[日付×PC])
    """
    import pandas as pd

    from engine.common.pca import principal_components

    x = changes_bp.dropna()
    values = x.to_numpy(dtype=float)
    result = principal_components(values)
    k = min(n_components, values.shape[1])
    names = [f"PC{i + 1}" for i in range(k)]
    ratio = pd.Series(result.eigenvalues[:k] / result.eigenvalues.sum(), index=names, name="explained")
    loadings = pd.DataFrame(result.vectors[:, :k], index=x.columns, columns=names)
    scores = pd.DataFrame((values - values.mean(axis=0)) @ result.vectors[:, :k], index=x.index, columns=names)
    return ratio, loadings, scores
