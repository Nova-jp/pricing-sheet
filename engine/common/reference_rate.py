"""
ASWのリファレンス: 償還日に一番近い年限のスポットのスワップと、そのレート(カーブに使ったクォート)。

ASWPricerの銘柄の表(償還日)と、インボイススプレッドの欄(CTDの償還日)で、ASW・インボイススプレッドを
「何年のスワップに対してか」の目安として並べる(ユーザー指示 2026-12-04)。値は計算に使ったカーブの元のレート
そのもの(ライブのレート、過去の評価日ならDBのその日のレート)で、カーブから引き直した値ではない。

■ 選び方(ユーザー判断 2026-12-04)
  - 候補はカーブに使っているテナー(Mainの採否フラグ≠0、ブートストラップに入ったもの)のうち1Y以上
    (12M/24M/36M は 1Y/2Y/3Y、15M・18M・21M も含む)。O/N・週物・月物(1年未満)・会合スワップは使わない。
  - 各テナーの満期日 = スポット日 + 期間(日本のカレンダー、Modified Following)。償還日との日数の差が
    一番小さいテナー。同じ差なら短いほう。
"""

from datetime import date
from typing import Mapping, NamedTuple, Optional

import QuantLib as ql

from engine.common.conventions import CALENDAR
from engine.common.curve import normalize_tenor

MIN_MONTHS = 12


class ReferenceRate(NamedTuple):
    tenor: str  # 表示用の表記(大文字、12M → 1Y)
    rate: float  # %(カーブに使ったクォート)
    end: date  # スポット日 + 期間


def _months(label: str) -> Optional[int]:
    try:
        period = ql.PeriodParser.parse(normalize_tenor(label).upper())
    except RuntimeError:
        return None
    if period.units() == ql.Years:
        return period.length() * 12
    if period.units() == ql.Months:
        return period.length()
    return None


def nearest(spot_date: date, quotes: Mapping[str, float], maturity: date) -> Optional[ReferenceRate]:
    """quotes: {テナーのラベル: レート%}(候補にするテナーだけ)。1Y以上の候補が無ければ None。"""
    candidates = []
    spot = ql.Date.from_date(spot_date)
    for label, rate in quotes.items():
        months = _months(label)
        if months is None or months < MIN_MONTHS or rate is None:
            continue
        end = CALENDAR.advance(spot, ql.Period(months, ql.Months), ql.ModifiedFollowing).to_date()
        candidates.append((abs((end - maturity).days), months, ReferenceRate(normalize_tenor(label).upper(), rate, end)))
    if not candidates:
        return None
    return min(candidates, key=lambda c: (c[0], c[1]))[2]


def for_curves(curves, maturity: date) -> Optional[ReferenceRate]:
    """curves: market.CurveSet。候補はそのカーブに使ったテナー(採否フラグ≠0でブートストラップに入ったもの)。"""
    used = set(curves.base_curve.used_tenors)
    quotes = {label: rate for label, rate in curves.snapshot.quotes if normalize_tenor(label) in used}
    return nearest(curves.spot_date, quotes, maturity)
