"""
JGB(固定利付国債)の市場の規約。単利⇔単価・経過利子・利払日・受渡日。

現物オプション(engine/bond_option/)が使う。規則はユーザーのプライサー(正)と照合して特定した
(docs/bond_option.md)。利回り・利率は%、単価は額面100円あたりの円で扱う。
BondOption.xlsmでは、単利⇔単価・経過利子・受渡日はExcelの式(名前付きLAMBDAとWORKDAY等)で同じ計算をする
(手で値を上書きしても動くように)。ここの関数は、サンプルとの照合(テスト)とシートの式の確認に使う。

■ QuantLibとの分担
  - 日数(うるう日除き)・経過利子・利払日・営業日は QuantLib(ql.Actual365Fixed(NoLeap)、
    FixedRateBond(Actual365Fixed).accruedAmount、ql.Schedule、ql.Japan())。
  - 単利⇔単価だけは自前の式。QuantLibの ql.Simple の利回りは各キャッシュフローを 1/(1+y·t) で
    割り引く別の定義で、JGBの単利 (c + (100−P)/n)/P に当たるものが無いため(確認済み。
    10年債で約0.12%違う)。

■ 利払日
  償還日から半年ごとに遡った名目の日付(休日調整なし)。初回の利払期間が変則な銘柄
  (例 JN487: 発行日8/3、初回利払日2027/2/1)も名目の利払日(8/1)から経過利子を数える
  (LSEGの経過利子と一致)。発行日より前の利払期間もスケジュールに含むが、受渡日より前の
  キャッシュフローは計算に使われない。

■ 端数処理
  単価・単利は小数3桁で切り捨て(市場の規則)。負の値は0に近い側に切る(ExcelのROUNDDOWNと同じ。
  負の利回りの市場の慣行は未確認で、暫定。docs/roadmap.mdの14 #4)。日数は「うるう日(2/29)を除く日数/365」。
"""

import math
from bisect import bisect_right
from datetime import date
from functools import lru_cache
from typing import List, NamedTuple, Tuple

import QuantLib as ql

from engine.common.conventions import CALENDAR

NO_LEAP = ql.Actual365Fixed(ql.Actual365Fixed.NoLeap)
ACCRUAL = ql.Actual365Fixed()  # 経過利子は暦日/365(うるう日を含む)
_SCHEDULE_YEARS = 41  # 償還日から遡ってスケジュールを作る年数(40年債+余裕)


class Jgb(NamedTuple):
    coupon: float  # 表面利率(%)
    maturity: date


def truncate3(x: float) -> float:
    """小数3桁で切り捨て(0に近い側、ExcelのROUNDDOWN)。x*1000 の浮動小数点の誤差(91.30099999…)で
    1つ下がらないように丸めてから切る。"""
    return math.trunc(round(x * 1000, 6)) / 1000


def _qd(d: date) -> ql.Date:
    return ql.Date.from_date(d)


def years_to_maturity(bond: Jgb, start: date) -> float:
    """n = うるう日を除く日数(start→償還日)/365。"""
    if start >= bond.maturity:
        raise ValueError(f"起点 {start} が償還日 {bond.maturity} 以降です")
    return NO_LEAP.dayCount(_qd(start), _qd(bond.maturity)) / 365


def price_from_simple_yield(bond: Jgb, simple_yield: float, start: date) -> float:
    """単利(%) → 単価。P = (c + 100/n) / (y + 100/n) × 100 を小数3桁で切り捨て。"""
    n = years_to_maturity(bond, start)
    return truncate3(100 * (bond.coupon + 100 / n) / (simple_yield + 100 / n))


def simple_yield_from_price(bond: Jgb, price: float, start: date) -> float:
    """単価 → 単利(%)。y = (c + (100 − P)/n) / P × 100 を小数3桁で切り捨て。"""
    n = years_to_maturity(bond, start)
    return truncate3((bond.coupon + (100 - price) / n) / price * 100)


@lru_cache(maxsize=1024)
def schedule(bond: Jgb) -> ql.Schedule:
    """償還日から半年ごとに遡る利払日(休日調整なし)。"""
    maturity = _qd(bond.maturity)
    start = maturity - ql.Period(12 * _SCHEDULE_YEARS, ql.Months)
    return ql.Schedule(
        start, maturity, ql.Period(ql.Semiannual), ql.NullCalendar(), ql.Unadjusted, ql.Unadjusted,
        ql.DateGeneration.Backward, False,
    )


@lru_cache(maxsize=1024)
def ql_bond(bond: Jgb, day_counter_name: str = "accrual") -> ql.FixedRateBond:
    """QuantLibの債券(額面100、受渡日は引数で渡すので settlementDays=0)。
    day_counter_name: "accrual"=経過利子用(暦日/365)、"no_leap"=複利・デュレーション用(うるう日除き/365)。"""
    dc = ACCRUAL if day_counter_name == "accrual" else NO_LEAP
    return ql.FixedRateBond(0, 100.0, schedule(bond), [bond.coupon / 100], dc)


def accrued_interest(bond: Jgb, settle: date) -> float:
    """経過利子 = 利率 × 暦日(前回利払日→受渡日)/365。"""
    return ql.BondFunctions.accruedAmount(ql_bond(bond), _qd(settle))


@lru_cache(maxsize=1024)
def _schedule_dates(bond: Jgb) -> Tuple[date, ...]:
    return tuple(d.to_date() for d in schedule(bond))


def coupon_dates(bond: Jgb, after: date, until: date) -> List[date]:
    """after < 利払日 ≤ until の利払日(名目の日付)。スケジュールの日付の一覧を二分探索する
    (毎回 ql.Schedule を走査すると、ヒストリカルのベーシスで計算時間の9割を占めたため)。"""
    dates = _schedule_dates(bond)
    return list(dates[bisect_right(dates, after):bisect_right(dates, until)])


def compound_yield(bond: Jgb, dirty: float, settle: date, truncate: bool = True) -> float:
    """利含み単価 dirty に一致する半年複利(%、うるう日除き/365、受渡日起点)を小数3桁で切り捨てる。
    現物オプションの先渡複利(先渡dirty・行使後の受渡日)とアセットスワップの複利(スポット)が使う。
    truncate=False は切り捨てない(現物オプションのヒストリカル・ボラ。0.1bpの切り捨てを日次変化に入れない)。"""
    y = ql.BondFunctions.bondYield(
        ql_bond(bond, "no_leap"), ql.BondPrice(dirty, ql.BondPrice.Dirty), NO_LEAP, ql.Compounded,
        ql.Semiannual, _qd(settle), 1.0e-12, 100, 0.02,
    )
    return truncate3(y * 100) if truncate else y * 100


def dirty_price(bond: Jgb, compound_yield_pct: float, settle: date) -> float:
    """半年複利(%、compound_yieldの値)での利含み単価(額面100円、受渡日起点。dollar_durationと同じ利回り・日数)。"""
    b = ql_bond(bond, "no_leap")
    rate = ql.InterestRate(compound_yield_pct / 100, NO_LEAP, ql.Compounded, ql.Semiannual)
    qd = _qd(settle)
    return ql.BondFunctions.cleanPrice(b, rate, qd) + ql.BondFunctions.accruedAmount(b, qd)


def dollar_duration(bond: Jgb, compound_yield_pct: float, settle: date) -> float:
    """半年複利(%、compound_yieldの値)での DD = −dP/dy(利含み単価、額面100円、利回り1%あたり)。"""
    b = ql_bond(bond, "no_leap")
    rate = ql.InterestRate(compound_yield_pct / 100, NO_LEAP, ql.Compounded, ql.Semiannual)
    qd = _qd(settle)
    dirty = ql.BondFunctions.cleanPrice(b, rate, qd) + ql.BondFunctions.accruedAmount(b, qd)
    return ql.BondFunctions.duration(b, rate, ql.Duration.Modified, qd) * dirty / 100


def dollar_convexity(bond: Jgb, compound_yield_pct: float, settle: date) -> float:
    """半年複利(%)での d²P/dy²(利含み単価、額面100円、利回り1%の2乗あたり。dollar_durationと同じ利回り・日数)。
    1bpの2乗あたりはこの値 / 10^4。"""
    b = ql_bond(bond, "no_leap")
    rate = ql.InterestRate(compound_yield_pct / 100, NO_LEAP, ql.Compounded, ql.Semiannual)
    qd = _qd(settle)
    dirty = ql.BondFunctions.cleanPrice(b, rate, qd) + ql.BondFunctions.accruedAmount(b, qd)
    return ql.BondFunctions.convexity(b, rate, qd) * dirty / 10000


class ForwardPrice(NamedTuple):
    clean: float
    dirty: float


def forward_price(bond: Jgb, spot_clean: float, spot_settle: date, forward_settle: date, repo: float) -> ForwardPrice:
    """スポット単価をレポ(%、単利・暦日/365)で先の受渡日まで延ばす(JGBのレポの慣行)。
    dirty = (P0 + AI(s0)) × (1 + r × 暦日(s0→se)/365) − Σ c/2 × (1 + r × 暦日(利払日→se)/365)
    clean = dirty − AI(se)。丸めない。現物オプションの先渡価格(docs/bond_option.md の F6)と
    国債先物のネットベーシス(engine/common/jgb_futures.py)が使う。"""
    if forward_settle < spot_settle:
        raise ValueError(f"先の受渡日 {forward_settle} がスポット受渡日 {spot_settle} より前です")
    r = repo / 100
    dirty = (spot_clean + accrued_interest(bond, spot_settle)) * (1 + r * (forward_settle - spot_settle).days / 365)
    for d in coupon_dates(bond, spot_settle, forward_settle):
        dirty -= bond.coupon / 2 * (1 + r * (forward_settle - d).days / 365)
    return ForwardPrice(clean=dirty - accrued_interest(bond, forward_settle), dirty=dirty)


def settlement_date(trade_date: date, days: int) -> date:
    """取引日・行使日の T+days(日本の営業日)。スポット受渡は T+1。"""
    return CALENDAR.advance(_qd(trade_date), int(days), ql.Days).to_date()
