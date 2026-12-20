"""
ボンドのベガ(現物オプション・国債先物オプション)を、Positionシートのベガの格子(行=満期 × 列=原資産)に振り分ける
(2026-12-20、ユーザー指示)。

■ 何をベガとするか
  現物オプションのボラは、基準日のスワップションのvolの格子から補間した値(engine/common/option/bond/vol.py。
  満期 = オプションの満期、原資産 = オプションの満期 → 償還日)× Vol ratio。約定ごとのベガ(BondOptのAD列、
  百万円 / 補間したスワップションのvol 1bp)を、**補間に使った格子の点ごとの微分** dσ/dσ_ij で格子の点に分ける:
    ベガ_ij = ベガ × ∂σ/∂σ_ij
  原資産の向きはvolの線形補間なので重みは線形、満期の向きは分散(σ²t)の線形補間なので
    ∂σ/∂v_k = w_k × v_k × t_k / (σ × t)(w_k = 分散の補間の重み、t = 営業日数)。
  格子の外は端の値で平らに延ばす補間なので、端の点に全部載る(1M未満の満期は1M、30Y超の原資産は30Y)。
  これで Σ ベガ_ij × Δσ_ij = ベガ × Δσ(一次)になり、格子のVol moveから出すベガのPLが、価格に使ったvolの動きとそろう。
  重みの和はちょうど1にはならない(分散の補間のため。格子が平らなら1)。
  国債先物オプション(価格のvolで評価)も、CTDの利回りのbp volに直したベガ(FutOptのシートの数式)を、
  (取引最終日、CTDの償還日)の同じ補間の重みで載せる(先物オプションの利回りのvolが、補間したスワップションの
  volと同じだけ動くとみなす近似。ユーザー指示)。Vol ratioは引けで固定とみなす。

■ 暦日ベースへの換算
  DBのvol(と補間したvol)は営業日ベース、Positionのベガの格子(会社のベガ)とVol moveは暦日ベース。
  σ_暦日 = σ_営業日 × f(f = 満期ごとの掛け目 swaption.calendar_factor、基準日)なので、
    ベガ_暦日 = ベガ_営業日 / f(その格子の点の満期の掛け目)
  にしてから格子に入れる。

■ DBの格子 → Positionの格子
  DBの点(例 1Mx8Y)の満期・原資産を年数にし、Positionの格子の点に線形に分ける(engine/position/vega.py の split。
  会社のベガと同じ分け方)。点ちょうどならその点(6Y・8Y・9Y の原資産は 5Y/7Y・7Y/10Y に分かれる)。
"""

from bisect import bisect_left
from datetime import date
from typing import Dict, List, Sequence, Tuple

from engine.common import udf_common
from engine.common.option import term
from engine.common.option.bond import vol as bond_vol
from engine.common.option.swaption import convert as swaption
from engine.position import vega

Point = Tuple[str, str]  # (満期の表記, 原資産の表記)  例 ("1M", "10Y")


def _linear_weights(xs: Sequence[float], x: float) -> List[Tuple[int, float]]:
    """vol.py の _linear と同じ補間(範囲外は端の値)の、点ごとの重み。"""
    if x <= xs[0]:
        return [(0, 1.0)]
    if x >= xs[-1]:
        return [(len(xs) - 1, 1.0)]
    i = bisect_left(xs, x)
    w = (x - xs[i - 1]) / (xs[i] - xs[i - 1])
    return [(i - 1, 1.0 - w), (i, w)]


class VolGrid:
    """基準日のスワップションのvolの格子(vol.py の build_grid と同じ点)に、点の表記を残したもの。"""

    def __init__(self, rows: Sequence[Sequence], base_date: date, mode: str = term.CONTINUOUS_MODE):
        self.base_date, self.mode = base_date, mode
        by_expiry: Dict[float, Dict[float, Tuple[float, Point]]] = {}
        for row in rows:
            if not row or row[0] in (None, ""):
                continue
            v = bond_vol._as_vol(bond_vol._value(row))
            if v is None:
                continue
            expiry, tail = bond_vol.parse_label(row[0])
            days = bond_vol._expiry_days(base_date, expiry, mode)
            e_label, t_label = (part.strip() for part in str(row[0]).upper().split("X"))
            point = (e_label, t_label)
            by_expiry.setdefault(days, {})[bond_vol._tenor_years(tail)] = (v, point)
        self.expiries = sorted(by_expiry)
        self.rows = [sorted(by_expiry[t].items()) for t in self.expiries]  # [(原資産の年数, (vol, 点))]
        if not self.expiries:
            raise ValueError(f"{base_date}のスワップションのvolがDBにありません")

    def as_grid(self) -> Dict[float, List[Tuple[float, float]]]:
        """vol.interpolate に渡す形。"""
        return {t: [(y, v) for y, (v, _) in row] for t, row in zip(self.expiries, self.rows)}

    def weights(self, expiry_days: float, tenor_years: float) -> Dict[Point, float]:
        """補間したvol σ(expiry_days, tenor_years) の、格子の点ごとの微分 ∂σ/∂σ_点。"""
        per_expiry = []  # 満期ごとの (原資産方向に補間したvol v_k, {点: ∂v_k/∂σ_点})
        for row in self.rows:
            tenors = [y for y, _ in row]
            wts = _linear_weights(tenors, tenor_years)
            v = sum(w * row[j][1][0] for j, w in wts)
            per_expiry.append((v, {row[j][1][1]: w for j, w in wts}))
        es = self.expiries
        if expiry_days <= es[0]:
            return dict(per_expiry[0][1])
        if expiry_days >= es[-1]:
            return dict(per_expiry[-1][1])
        sigma = bond_vol.interpolate(self.as_grid(), expiry_days, tenor_years)
        out: Dict[Point, float] = {}
        for k, w in _linear_weights(es, expiry_days):
            v_k, inner = per_expiry[k]
            d_sigma = w * v_k * es[k] / (sigma * expiry_days)
            for point, a in inner.items():
                out[point] = out.get(point, 0.0) + d_sigma * a
        return out


def grid(vol_rows: Sequence[Sequence], base_date: date, expiries: Sequence, maturities: Sequence,
         vegas: Sequence, expiry_labels: Sequence[str], tail_labels: Sequence[str],
         mode: str = term.CONTINUOUS_MODE) -> List[List[object]]:
    """行ごとの オプションの満期・原資産の償還日(CTDの償還日)・ベガ(百万円 / 営業日ベースのvol 1bp)を、
    暦日ベースのベガにしてPositionの格子(expiry_labels × tail_labels)に足したもの。どの行も載らなかったマスは空欄("")。
    ベガが空欄・数値でない行は飛ばす(満期が近い行・Expiredの行はシートが空欄にして渡す)。日付が読めない・
    満期を過ぎた行はエラー(黙って落とすと格子の合計が欠けるため)。"""
    e_axis = vega._axis(expiry_labels, "満期")
    t_axis = vega._axis(tail_labels, "原資産")
    out = [[0.0] * len(t_axis) for _ in e_axis]
    used = [[False] * len(t_axis) for _ in e_axis]
    vg = VolGrid(vol_rows, base_date, mode)
    factors: Dict[str, float] = {}
    place: Dict[Point, List[Tuple[int, int, float]]] = {}

    for i, (expiry, maturity, v) in enumerate(zip(*(list(c) for c in (expiries, maturities, vegas))), start=1):
        if udf_common._is_blank(v) or isinstance(v, bool):
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        te, mat = udf_common._to_date(expiry), udf_common._to_date(maturity)
        if te is None or mat is None:
            raise ValueError(f"{i}行目: 満期か償還日が日付ではありません({expiry!r}・{maturity!r})")
        days = term.remaining_days(base_date, te, mode=mode)
        if days < 0:
            raise ValueError(f"{i}行目: 満期 {te} が基準日 {base_date} より前です")
        if mat <= te:
            raise ValueError(f"{i}行目: 償還日 {mat} が満期 {te} 以前です")
        for point, w in vg.weights(days, bond_vol._years(te, mat)).items():
            e, t = point
            if e not in factors:
                factors[e] = swaption.calendar_factor(base_date, e, mode)
            if point not in place:
                ye, yt = vega.years(e), vega.years(t)
                place[point] = [(a, b, wa * wb) for a, wa in vega.split(ye, e_axis) for b, wb in vega.split(yt, t_axis)]
            for a, b, wab in place[point]:
                out[a][b] += v * w / factors[e] * wab
                used[a][b] = True
    return [[out[a][b] if used[a][b] else "" for b in range(len(t_axis))] for a in range(len(e_axis))]
