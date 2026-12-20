"""
アセットスワップ(ASWPricerシート)の計算。現物の複利・MMS(マッチド・マチュリティ・スワップ)・par-par ASW。

■ 定義(Neonの ASW_data と同じ。書き込み元は別プロジェクト market-analysis の QuantLibHelper.calculate_mms)
  ASW = 現物の複利 − MMS。引き算はExcelの式で行い、ここでは複利とMMSを返す。現物の複利(spot_bond)とMMS(mms_rate)は
  朝バッチの日次ASWと共有するため engine/common/asw.py に置く。
  - 現物の複利: 引け値(DB)の単利+スライドの単利 → 単価(スポット受渡 T+1、小数3桁で切り捨て)→
    利含み単価に一致する半年複利(うるう日除き/365、小数3桁で切り捨て。bond.compound_yield。
    Neon側はJSDAの平均値の複利で、同じく小数3桁)。
  - MMS: 起算日=スポット(T+2)、満期日=償還日(Modified Following)、償還日から遡る日程(roll conv=BWD)、
    固定側 Act/365・PA/SA、変動側も同じ頻度のOISのパーレート(swap_pricerの経路。PricingSheetの
    パーレートと同じカーブ)。PA/SAの差がNeonと0.01bpの範囲で一致することを確認済み(2026-09-25のDB)。
■ 約定したASWのヘッジ(ASWPricerシートのTraded ASWのブロック)
  ASWを固定するとMMSの1bpは複利の1bpなので、現物のリスクは複利を1bp動かしたときの利含み単価の変化で測り
  (bond_bpv)、スワップはアニュイティデルタ(pricing表のadj_notionalと同じ基準)で合わせる。
  ヘッジ比率とノーショナルの掛け算・MMSのレート(複利−約定ASW)はシートの式で計算する。
■ par-par ASW(参考値)
  額面で現物を買い(利含み単価を払う)、現物のクーポン・償還を払ってTONA+スプレッドを受けるスワップの
  スプレッド(bp)。QuantLibの ql.AssetSwap(parAssetSwap=True)の fairSpread。変動側の日程はMMSと同じ
  起算日・満期日・頻度・roll conv。発行日前の新発債は受渡日(発行日)までの営業日数を債券の受渡の日数にする。
"""

import QuantLib as ql

from engine.common import bond
from engine.common.asw import SPOT_SETTLEMENT_DAYS, SpotBond
from engine.common.conventions import CALENDAR, FREQ_TO_QL_FREQUENCY, rule_and_eom
from engine.common.market_data import Market
from engine.common.terms import SwapTerms

OKU = 100_000_000  # 額面1億円


def bond_bpv(jgb: bond.Jgb, spot: SpotBond) -> float:
    """額面1億円の現物の、複利1bpあたりの価値の変化の大きさ(円、正の数)。"""
    per_100_per_pct = bond.dollar_duration(jgb, spot.compound_yield, spot.settle)
    return per_100_per_pct / 100 * OKU / 100


def _settlement_days(valuation_date, settle) -> int:
    """評価日から受渡日までの営業日数(T+1。発行日前の新発債は発行日までの日数)。"""
    start = ql.Date.from_date(valuation_date)
    n = SPOT_SETTLEMENT_DAYS
    while CALENDAR.advance(start, n, ql.Days).to_date() < settle:
        n += 1
    return n


def _asset_swap_bond(jgb: bond.Jgb, settlement_days: int = SPOT_SETTLEMENT_DAYS) -> ql.FixedRateBond:
    """ql.AssetSwap用の債券。利払日は bond.schedule と同じ名目の日付(休日調整なし)だが、受渡日を
    日本の営業日で数えるためカレンダーは ql.Japan() にする(bond.schedule は NullCalendar で、T+1 が
    土曜になる)。支払日は翌営業日(Following)。"""
    maturity = ql.Date.from_date(jgb.maturity)
    schedule = ql.Schedule(
        maturity - ql.Period(12 * bond._SCHEDULE_YEARS, ql.Months), maturity, ql.Period(ql.Semiannual),
        CALENDAR, ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, False,
    )
    return ql.FixedRateBond(settlement_days, 100.0, schedule, [jgb.coupon / 100], bond.ACCRUAL)


def par_par_spread_bp(market: Market, jgb: bond.Jgb, spot: SpotBond, terms: SwapTerms) -> float:
    """par-par ASWのスプレッド(bp)。terms: MMSと同じ取引条件(変動側の日程に使う)。"""
    if terms.start < market.valuation_date:
        raise ValueError(f"par-par ASWは起算日 {terms.start} が評価日より前だと計算できません")
    ql.Settings.instance().evaluationDate = ql.Date.from_date(market.valuation_date)
    conv = terms.convention
    rule, end_of_month = rule_and_eom(conv.roll_conv)
    float_schedule = ql.Schedule(
        ql.Date.from_date(terms.start), ql.Date.from_date(terms.end), ql.Period(FREQ_TO_QL_FREQUENCY[conv.float_freq]),
        CALENDAR, ql.ModifiedFollowing, ql.ModifiedFollowing, rule, end_of_month,
    )
    qb = _asset_swap_bond(jgb, _settlement_days(market.valuation_date, spot.settle))
    if qb.settlementDate().to_date() != spot.settle:
        raise ValueError(f"QuantLibの受渡日 {qb.settlementDate().to_date()} が {spot.settle} と違います")
    swap = ql.AssetSwap(
        True, qb, spot.price, market.index, 0.0, float_schedule, market.index.dayCounter(), True,
    )
    swap.setPricingEngine(ql.DiscountingSwapEngine(market.curve))
    return swap.fairSpread() * 1e4
