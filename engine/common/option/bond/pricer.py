"""
国債店頭オプション(ヨーロピアン、現物受渡)の計算。先渡価格・先渡複利・先渡DD/MD・期間・Black式・
ITMバイライトのストライク。

式は docs/bond_option.md の F6〜F11。ユーザーのプライサー(正)の4サンプルとプレミアム4桁まで一致。
利回り・レポ・価格ボラは%、単価は額面100円あたりの円。
BondOption.xlsmでは、先渡価格(F6)と期間はExcelの式で同じ計算をする(手で値を上書きしても動くように)。
forward_price(F6、実体は engine/common/bond.py。国債先物のベーシスと共用)は、
サンプルとの照合(テスト)とシートの式の確認に使う。期間Tは engine/common/option/term.py(シートは表UDF OptionTermTable)。

■ QuantLibとの分担
  - 先渡複利・デュレーション(BondFunctions.bondYield/duration)、Black式(ql.blackFormula)は QuantLib。
  - 先渡価格だけは自前の式。ql.BondForward は期中の利払を曲線のDFで割り引く
    (c(1+rT)/(1+r·tc))が、JGBのレポの慣行は c(1+r(T−tc))で、レポ20%・6Mで約0.0011円ずれる。
    スポット価格も曲線から計算する作りで、市場の単価を入れられない。

■ 期間と年率
  T = 満期までの営業日数/252(term.option_term)、価格ボラ = bp vol(bp/日) × √252 × MD。
  標準偏差 = 価格ボラ × √T = bp vol × MD × √営業日数 なので、252はプレミアムには効かない。
  T = 0(満期日の当日。term.py)は時間価値なし: プレミアム = 本源的価値、デルタ = ITMなら±1・OTM(ATMを含む)なら0、
  ガンマ・ベガ・セータ = 0。プレミアムからのボラの逆算はできない(エラー)。
"""

from datetime import date
from typing import NamedTuple

import QuantLib as ql

from engine.common.bond import (  # noqa: F401
    NO_LEAP, ForwardPrice, Jgb, dirty_price, dollar_convexity, dollar_duration, forward_price, ql_bond, truncate3,
)
from engine.common.bond import compound_yield as bond_compound_yield
from engine.common.option.term import ONE_DAY

CALL = "CALL"
PUT = "PUT"


class ForwardDuration(NamedTuple):
    compound_yield: float  # 先渡複利(%、小数3桁で切り捨て)
    dollar_duration: float  # DD = −dP/dy(額面100円、利回り1%あたり)
    modified_duration: float  # MD = DD / 先渡dirty × 100
    dollar_convexity: float  # d²P/dy²(額面100円、利回り1%の2乗あたり)


def forward_duration(bond: Jgb, forward_dirty: float, forward_settle: date) -> ForwardDuration:
    """F7・F8: 先渡dirtyに一致する半年複利(うるう日除き/365、受渡日起点)を小数3桁で切り捨て、
    その利回りでの −dP/dy を DD、DD/先渡dirty を MD とする(分母はレポで計算した先渡dirty)。
    同じ利回りでの d²P/dy² も返す。"""
    compound_yield = bond_compound_yield(bond, forward_dirty, forward_settle)
    dd = dollar_duration(bond, compound_yield, forward_settle)
    return ForwardDuration(compound_yield, dd, dd / forward_dirty * 100,
                           dollar_convexity(bond, compound_yield, forward_settle))


class SpotDuration(NamedTuple):
    dollar_duration: float  # DD = −dP/dy(額面100円、スポットの複利1%あたり)
    dollar_convexity: float  # d²P/dy²(額面100円、スポットの複利1%の2乗あたり)


def spot_duration(bond: Jgb, spot_dirty: float, spot_settle: date) -> SpotDuration:
    """F12: グリークスのデルタ・ガンマを金利1bpに換えるのに使う、スポットのDDとd²P/dy²。
    利回りはスポットの利含み単価に合う半年複利(スポット受渡日起点、切り捨てない)。PositionSheetの現物・現物オプション
    (engine/position/bonds.py の dP・d2P)と同じ値(dP = −DD/100、d2P = d²P/dy²/10⁴)。"""
    compound_yield = bond_compound_yield(bond, spot_dirty, spot_settle, truncate=False)
    return SpotDuration(dollar_duration(bond, compound_yield, spot_settle),
                        dollar_convexity(bond, compound_yield, spot_settle))


def futures_option_duration(bond: Jgb, forward_dirty: float, delivery: date, risk_start: date) -> ForwardDuration:
    """国債先物オプション(BondOption.xlsmのFutOpt)のbp volの換算に使う、CTDのDD。
    利回りは先物の受渡日起点の先渡複利(先渡dirty = 先物 × CF + 受渡日の経過利子、F7と同じ切り捨て)。
    DD・MD・CXはその利回りのまま risk_start(オプションの取引最終日の翌営業日)を起点にする。
    先物を「持った日のCTDの現物」とみなす取り決め(docs/decisions.md の「先物のデュレーション」)。"""
    compound_yield = bond_compound_yield(bond, forward_dirty, delivery)
    dd = dollar_duration(bond, compound_yield, risk_start)
    return ForwardDuration(compound_yield, dd, dd / dirty_price(bond, compound_yield, risk_start) * 100,
                           dollar_convexity(bond, compound_yield, risk_start))


def parse_option_type(value) -> int:
    text = str(value).strip().upper()
    if text in (CALL, "C"):
        return ql.Option.Call
    if text in (PUT, "P"):
        return ql.Option.Put
    raise ValueError(f"Call/Putのいずれかを指定してください: {value!r}")


def _check(price_vol: float, term: float) -> None:
    if price_vol < 0 or term < 0:
        raise ValueError(f"価格ボラ・期間は0以上の値です: vol={price_vol}, T={term}")


def intrinsic(option_type, forward: float, strike: float) -> float:
    """本源的価値(T = 0 のプレミアム)。"""
    if parse_option_type(option_type) == ql.Option.Call:
        return float(max(forward - strike, 0.0))
    return float(max(strike - forward, 0.0))


def black_premium(option_type, forward: float, strike: float, price_vol: float, term: float) -> float:
    """F10: Black式(割引なし)。forward=先渡clean、strike=ストライク単価、price_vol=価格ボラ(%/年)、
    term=T。額面100円あたりの円を返す(銭はその×100)。T = 0 は本源的価値。"""
    _check(price_vol, term)
    if term == 0:
        return intrinsic(option_type, forward, strike)
    std_dev = price_vol / 100 * term ** 0.5
    return ql.blackFormula(parse_option_type(option_type), strike, forward, std_dev)


def implied_price_vol(option_type, forward: float, strike: float, premium: float, term: float) -> float:
    """F10の逆: Black式(割引なし)で premium を再現する価格ボラ(%/年。QuantLibの blackFormulaImpliedStdDev)。
    国債先物オプション(PositionSheetのFutOpt・LiveScreenのFutOpt)で使う。premium が本源的価値以下ならエラー。"""
    if term <= 0:
        raise ValueError(f"満期日の当日(T = {term})は時間価値が無いので、ボラを逆算できません")
    kind = parse_option_type(option_type)
    value = intrinsic(option_type, forward, strike)
    if premium <= value:
        raise ValueError(f"プレミアム {premium} が本源的価値 {value:.6f} 以下なので、ボラを逆算できません")
    std_dev = ql.blackFormulaImpliedStdDev(kind, strike, forward, premium, 1.0, 0.0, 0.01, 1e-12, 1000)
    return std_dev / term ** 0.5 * 100


class BlackGreeks(NamedTuple):
    premium: float  # 額面100円あたりの円(F10)
    delta: float  # ∂プレミアム/∂先渡clean(コールは0〜1、プットは−1〜0)
    gamma: float  # ∂²プレミアム/∂先渡clean²(1円あたり)
    vega: float  # 価格ボラ1%(%/年)あたりのプレミアムの変化(円)
    theta: float  # 1営業日(T − term.ONE_DAY、先渡・ボラは同じ)でのプレミアムの変化(円、ふつうマイナス)


def black_greeks(option_type, forward: float, strike: float, price_vol: float, term: float) -> BlackGreeks:
    """F10のBlack式(割引なし)のグリークス(ql.BlackCalculator)。引数は black_premium と同じ。
    セータは期間だけを1営業日縮めた値との差(満期まで1営業日以内なら本源的価値との差)。
    T = 0 は本源的価値で、デルタはITMなら±1・OTM(ATMを含む)なら0、ガンマ・ベガ・セータは0
    (ql.BlackCalculator は標準偏差0のOTMのプットのデルタを1にするので使わない)。"""
    _check(price_vol, term)
    kind = parse_option_type(option_type)
    if term == 0:
        value = intrinsic(option_type, forward, strike)
        delta = 0.0 if value == 0 else (1.0 if kind == ql.Option.Call else -1.0)
        return BlackGreeks(value, delta, 0.0, 0.0, 0.0)
    calc = ql.BlackCalculator(ql.PlainVanillaPayoff(kind, strike), forward, price_vol / 100 * term ** 0.5, 1.0)
    premium = calc.value()
    later = max(term - ONE_DAY, 0.0)
    after = ql.blackFormula(kind, strike, forward, price_vol / 100 * later ** 0.5) if later > 0 else (
        intrinsic(option_type, forward, strike))
    return BlackGreeks(premium, calc.deltaForward(), calc.gammaForward(), calc.vega(term) / 100, after - premium)


def itm_buy_write_strike(forward: float, target: float, price_vol: float, term: float) -> float:
    """F11: ITMバイライト(債券を target=購入単価で買い、同時にコールを売る)のストライク。
    ストライク + コールのプレミアム = target になるKを解き、小数3桁で切り捨てる。
    f(K) = K + C(K) はKについて単調増加(傾き 1 − N(d2) > 0)で、K→0 で先渡価格F、K = target で
    target + C ≥ target なので、解があるのは target > F(キャリーが正)のときだけ。解は通常 K < F(ITM)。
    T = 0(満期日の当日)は f(K) = max(F, K) なので K = target(プレミアム0のOTMのコール)。"""
    if target <= forward:
        raise ValueError(
            f"購入単価 {target} が先渡価格 {forward} 以下のため、ストライク+プレミアム=購入単価になる"
            "ストライクがありません(キャリーが負)"
        )
    black_premium(CALL, forward, target, price_vol, term)  # 入力の確認(ボラ・期間)
    if term == 0:
        return truncate3(target)

    def excess(k: float) -> float:
        return k + black_premium(CALL, forward, k, price_vol, term) - target

    return truncate3(ql.Brent().solve(excess, 1.0e-10, (forward + target) / 2, 0.0, target))


def range_forward_strike(solve, fixed_strike: float, forward: float, call_vol: float, put_vol: float,
                         term: float, target_net: float = 0.0) -> float:
    """レンジフォワード(プットを買い、コールを売る。ストライクは別々)の、解く側の脚のストライクを小数3桁で
    切り捨てて返す。solve="Call"ならプットのストライク=fixed_strike としてコールのストライクを、"Put"なら
    コールのストライク=fixed_strike としてプットのストライクを解く。

    ネットの受け取り C(Kc) − P(Kp) = target_net(額面100円あたりの円、0ならゼロコスト)。ボラは脚ごと
    (call_vol・put_vol、価格ボラ%/年。スキューは脚ごとのボラで入れる。ストライクによってボラを動かさない)。
      - コールを解く: C(Kc) = P(Kp) + target_net。CはKについて単調減少(K→0でF、K→∞で0)なので、
        右辺が 0 < X < F のときだけ解がある。
      - プットを解く: P(Kp) = C(Kc) − target_net。PはKについて単調増加(K→0で0)なので、右辺が正のときだけ
        解がある(K = F + X で P ≥ X)。"""
    kind = parse_option_type(solve)
    if kind == ql.Option.Call:
        x = black_premium(PUT, forward, fixed_strike, put_vol, term) + target_net
        black_premium(CALL, forward, forward, call_vol, term)  # 入力の確認(ボラ・期間)
        if not 0 < x < forward:
            raise ValueError(f"コールのプレミアムを {x:.6f}円にするストライクがありません(0〜先渡価格の範囲外)")

        def gap(k: float) -> float:
            return black_premium(CALL, forward, k, call_vol, term) - x

        hi = forward * 2
        while gap(hi) > 0:
            hi *= 2
            if hi > forward * 1e3:
                raise ValueError(f"コールのプレミアムを {x:.6f}円にするストライクが見つかりません")
    else:
        x = black_premium(CALL, forward, fixed_strike, call_vol, term) - target_net
        black_premium(PUT, forward, forward, put_vol, term)  # 入力の確認(ボラ・期間)
        if x <= 0:
            raise ValueError(f"プットのプレミアムを {x:.6f}円にするストライクがありません(受け取りがコールのプレミアム以上)")

        def gap(k: float) -> float:
            return black_premium(PUT, forward, k, put_vol, term) - x

        hi = forward + x
    if gap(hi) == 0:
        return truncate3(hi)
    return truncate3(ql.Brent().solve(gap, 1.0e-10, min(forward, hi / 2), 1.0e-8, hi))
