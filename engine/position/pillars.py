"""
グリッドのピラー(ブックが渡す表示の並び)と、計算に使うピラー(カーブのバンプのテナー・現物の区間)の対応。

計算はカーブに使っている全部のテナー(O/N・1W・4M・15M等)でバンプ・区間分けするが、ブックのグリッドは
それより粗いピラー(1年以下は1M・2M・3M・6M・9M・12M、15M・21Mは無し。2026-12-17、ユーザー指示)で見る。
グリッドに無いテナーのリスクは按分せず、**長さがそれ以上で一番短いグリッドのピラーに全部まとめる**
(4M → 6M、15M → 18M、21M → 24M。O/N・1W → 1M)。いちばん長いピラーより先は、いちばん長いピラーへ。
現物の「満期が入る区間の長いほうのピラー」と同じ向き。

ガンマ(対角)はそのまま足す。まとめたピラーを一緒に動かしたときのガンマに入るはずの交差の項(4M×6M)は入らない。
"""

from typing import Dict, List, Optional, Sequence, Tuple

from engine.position.vega import years as _period_years

ON_LABELS = ("o/n", "on", "t/n", "tn", "s/n", "sn")
_ON_YEARS = 1.0 / 365.0


def tenor_years(label) -> Optional[float]:
    """「O/N」「1W」「4M」「1.5Y」→ 年数(O/N等は1日)。読めなければNone。"""
    key = str(label or "").strip().lower()
    if key in ON_LABELS:
        return _ON_YEARS
    return _period_years(key)


def _axis(pillars: Sequence[str]) -> List[Tuple[float, str]]:
    axis = []
    for p in pillars:
        y = tenor_years(p)
        if y is None:
            raise ValueError(f"ピラーの表記を読めません: {p!r}")
        axis.append((y, p))
    if not axis:
        raise ValueError("ピラーがありません")
    return axis


def display_label(label, pillars: Sequence[str]) -> str:
    """計算のピラー(カーブのテナー)→ グリッドのピラー。グリッドに同じ名前があればそれ(大文字・小文字は無視)、
    無ければ長さがそれ以上で一番短いピラー(無ければいちばん長いピラー)。"""
    key = str(label).strip()
    for p in pillars:
        if p.lower() == key.lower():
            return p
    y = tenor_years(key)
    if y is None:
        raise ValueError(f"テナーの表記を読めません: {label!r}")
    axis = _axis(pillars)
    longer = [(py, p) for py, p in axis if py >= y - 1e-9]
    return min(longer)[1] if longer else max(axis)[1]


def rebucket(values: Dict[str, float], pillars: Sequence[str]) -> List[float]:
    """{カーブのラベル: 値} → pillars の並びの値(グリッドに無いテナーは display_label のピラーに足す)。
    グリッドのピラーがカーブのラベルを全部含むなら、ラベルで引くのと同じ(今までの結果と変わらない)。"""
    out = [0.0] * len(pillars)
    if not values or not pillars:
        return out
    index = {p.lower(): i for i, p in enumerate(pillars)}
    for label, v in values.items():
        i = index.get(str(label).strip().lower())
        if i is None:
            i = index[display_label(label, pillars).lower()]
        out[i] += float(v)
    return out
