"""
今日約定したオプション(国債先物オプション・現物オプション・スワップション)のボラとグリークス(PositionSheetの
今日の取引の表)。2026-12-22、ユーザーと決定。

■ 何をするか
  約定の値(プレミアムと約定時の原資産、またはvol)からボラを1回だけ決め、そのボラのまま「今の原資産」で
  グリークスを計算する。デルタは今の相場で計算し直すので、Positionの Trades の列(デルタ)にそのまま足し、
  ガンマは Gamma の隣の Trades gamma の列に入れる(Gamma x move・ガンマのPLには入れない。入れるとデルタの
  変化を二重に数える)。PLは出さない(ユーザー決定)。満期が近くても特別扱いしない(ITM/OTMの判定に入れない)。

■ 期間
  満期までの期間は取引日(TradeDate、日付)から数える(term.option_term。Time decay のモード)。時刻では減らさない:
  約定時刻を持たないので、プレミアムから逆算したボラが日中に動かないようにするため(グリークスも同じ期間)。

■ 商品ごとの定義(既存の計算シートと同じ)
  - 国債先物オプション(FutOptシートと同じ): Black式(割引なし)の価格ボラ。デルタ・ガンマは先物の価格について、
    金利1bpへは CTD の dP / CF で直す(Positionの先物の限月の表の値)。bp vol(bp/営業日)= 価格ボラ × F × CF / DD / √252、
    DD = |dP| × 100(FutOptionブックの bp vol と同じ形。DDの起点だけスポット)。
  - 現物オプション(BondOptシートと同じ): 先渡価格(レポで延ばす、bond.forward_price)の Black式。スポットの単利 =
    基準日の引け + スライド。bp vol(bp/日)= 価格ボラ × 100 / (√252 × 先渡MD)(BondOptionブックと同じ)。
    デルタ・ガンマは原資産の銘柄の dP(基準日の引け、スポット受渡起点。BondOptシートの DZ と同じ)で金利1bpに直す。
    今の単利 = 基準日の引け + 今のスライド(Positionの Bond move をピラーの年数で直線補間した、銘柄の残存年数の値)。
  - スワップション: 原資産のフォワードスワップ(標準のOIS、満期日の2営業日後に開始)のバシュリエ式。volは営業日ベースの
    ノーマルvol(bp/年。ブックのスワップションのvolと同じ定義: σ√T = vol × √(営業日数 / 252))。PV = 想定元本 × 年金
    (今のカーブ、Σ DF × dcf)× バシュリエの値。プレミアムはTraditionと同じ、ストラドル・片側とも想定元本に対するbpの
    フォワード・プレミアム(年金を起算日へのフォワードにして割る)。ピラーへは原資産のスワップのピラーごとのデルタの
    形で分ける(会社のスワップションの満期が近い分と同じ。swaptions.pillar_split)。

■ 単位・符号
  枚数・額面・想定元本は買いが+、売りが−。デルタ 百万円/bp(金利が1bp上がったときのPVの変化)、ガンマ 百万円/bp²、
  ベガ 百万円 / ノーマルvol 1bp(年率)、セータ 百万円 / 1営業日。
"""

import math
from datetime import date
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

import QuantLib as ql

from engine.common import bond, jgb_futures
from engine.common.conventions import CALENDAR
from engine.common.option import term
from engine.common.option.bond import pricer
from engine.common.option.swaption import convert as swaption_convert
from engine.common.option.term import TRADING_DAYS
from engine.common.risk import bucketed_deltas, price
from engine.common.udf_common import _is_blank, _to_date
from engine.position import bonds, trades

SQRT_DAYS = math.sqrt(TRADING_DAYS)
BOND_SPOT_LAG = 1  # 現物のスポット受渡 T+1(スワップの T+2 とは別)
SWAPTION_START_LAG = swaption_convert.START_LAG_DAYS

_OPTION_LETTERS = "FGHJKMNQUVXZ"  # 先物オプションの限月の月コード(1〜12月。FutOptionブックと同じ)

FUT_OPT_HEADER = ["Underlying", "Expiry", "T", "Price vol (%)", "bp vol", "Delta (lots)", "Delta (mn/bp)",
                  "Gamma (mn/bp2)", "Vega (mn/bp vol)", "Theta (mn/bd)", "Message"]
BOND_OPT_HEADER = ["Pillar", "Close yield", "Trade yield", "Now yield", "Fwd clean", "Fwd MD", "T", "Price vol (%)",
                   "bp vol", "Delta (mn/bp)", "Gamma (mn/bp2)", "Vega (mn/bp vol)", "Theta (mn/bd)", "Message"]
SWAPTION_HEADER = ["Expiry date", "Start", "Fwd now (%)", "Days", "Normal vol", "bp vol", "Delta (mn/bp)",
                   "Gamma (mn/bp2)", "Vega (mn/bp vol)", "Theta (mn/bd)", "Message"]


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------

def _number(value, name: str) -> float:
    if _is_blank(value) or isinstance(value, bool):
        raise ValueError(f"{name}が空欄です")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}は数値です: {value!r}") from None


def _optional(value, name: str) -> Optional[float]:
    return None if _is_blank(value) else _number(value, name)


def _date(value, name: str) -> date:
    d = _to_date(value)
    if d is None:
        raise ValueError(f"{name}を日付で入れてください: {value!r}")
    return d


def _vol_source(premium, vol) -> str:
    """プレミアムとvolのどちらを使うか。両方入れたらエラー(黙って片方を使わない)。"""
    if not _is_blank(premium) and not _is_blank(vol):
        raise ValueError("PremiumとVolはどちらか一方だけを入れてください")
    if _is_blank(premium) and _is_blank(vol):
        raise ValueError("PremiumかVolを入れてください")
    return "premium" if not _is_blank(premium) else "vol"


def _blank_if_none(value):
    return "" if value is None else value


# ---------------------------------------------------------------------------
# 国債先物オプション
# ---------------------------------------------------------------------------

def parse_option_month(code, trade_date: date) -> Tuple[int, int]:
    """先物オプションの限月。`JBH7`(FutOptionブックの Option code。年は取引日以後で一番近い下1桁)、`2703`(YYMM)、
    `2027-03` を受け付ける → (年, 月)。"""
    text = str(code or "").strip().upper()
    if len(text) == 4 and text.startswith("JB") and text[2] in _OPTION_LETTERS and text[3].isdigit():
        month = _OPTION_LETTERS.index(text[2]) + 1
        year = trade_date.year // 10 * 10 + int(text[3])
        if year < trade_date.year:
            year += 10
        return year, month
    digits = text.replace("-", "")
    if digits.isdigit() and len(digits) in (4, 6):
        year = 2000 + int(digits[:2]) if len(digits) == 4 else int(digits[:4])
        month = int(digits[-2:])
        if 1 <= month <= 12:
            return year, month
    raise ValueError(f"先物オプションの限月を読めません(例 JBH7・2703): {code!r}")


class FutContract(NamedTuple):
    cf: float
    dp: float  # CTDの額面100円あたりの複利1bpの単価の変化(円/bp、マイナス)
    live: Optional[float]  # 今の先物の値段(無ければNone)


def fut_option_row(code, option_type, strike, lots, premium_sen, bp_vol, fut_at_trade,
                   contracts: Dict[str, FutContract], trade_date: date, mode: str) -> list:
    """1行の FUT_OPT_HEADER の値。contracts: 限月のラベル("2027-03")→ FutContract(Positionの先物の限月の表)。"""
    row: list = [""] * len(FUT_OPT_HEADER)
    year, month = parse_option_month(code, trade_date)
    underlying = jgb_futures.option_underlying(year, month)
    expiry = jgb_futures.option_last_trade_date(year, month)
    row[0:2] = [underlying.label, expiry]
    if expiry < trade_date:
        raise ValueError(f"Expired (last trade {expiry})")
    kind = pricer.CALL if pricer.parse_option_type(option_type) == ql.Option.Call else pricer.PUT
    k = _number(strike, "Strike")
    n = _number(lots, "Lots")
    c = contracts.get(underlying.label)
    if c is None:
        raise ValueError(f"{underlying.label}限はPositionの先物の限月の表(期近・期先)にありません")
    if c.live is None:
        raise ValueError(f"{underlying.label}限の今の値段がありません(先物のライブ)")
    dd = abs(c.dp) * 100.0
    t = term.option_term(trade_date, expiry, mode)
    row[2] = t
    source = _vol_source(premium_sen, bp_vol)
    f_ref = _optional(fut_at_trade, "Fut at trade")
    if source == "premium":
        if f_ref is None:
            raise ValueError("Premiumから逆算するには約定時の先物(Fut at trade)が要ります")
        if t == 0:
            raise ValueError("満期日の当日は時間価値が無いので、Premiumからボラを逆算できません(Volを入れてください)")
        vol = pricer.implied_price_vol(kind, f_ref, k, _number(premium_sen, "Premium") / 100.0, t)
    else:
        f_ref = c.live if f_ref is None else f_ref
        vol = _number(bp_vol, "Vol") * SQRT_DAYS * dd / (f_ref * c.cf)
    row[3] = vol
    row[4] = vol * f_ref * c.cf / dd / SQRT_DAYS
    g = pricer.black_greeks(kind, c.live, k, vol, t)
    row[5] = n * g.delta
    row[6] = n * g.delta * c.dp / c.cf
    row[7] = n * g.gamma * c.dp ** 2 / c.cf ** 2
    row[8] = n * g.vega * 100.0 * abs(c.dp) / (c.cf * c.live)
    row[9] = n * g.theta
    return row


def fut_option_rows(rows: Sequence[tuple], contracts: Dict[str, FutContract], trade_date: date,
                    mode: str) -> List[list]:
    """rows: [Code, C/P, Strike, Lots, Premium (sen), bp vol, Fut at trade] の行。Codeが空欄の行は空欄、
    エラーの行はMessageに理由(他の行は続ける)。"""
    out = []
    for r in rows:
        r = tuple(r) + (None,) * (7 - len(r))
        if _is_blank(r[0]):
            out.append([""] * len(FUT_OPT_HEADER))
            continue
        try:
            out.append(fut_option_row(*r[:7], contracts, trade_date, mode))
        except Exception as e:  # 行ごとにメッセージを出して他の行は続ける
            out.append([""] * (len(FUT_OPT_HEADER) - 1) + [str(e)])
    return out


# ---------------------------------------------------------------------------
# 現物オプション
# ---------------------------------------------------------------------------

def interpolate(years: Sequence, values: Sequence) -> Callable[[float], float]:
    """(年数, 値) の点を直線でつなぐ関数(外側は端の値)。数値でない点は使わない。点が無ければエラー。"""
    points = sorted((float(y), float(v)) for y, v in zip(years, values)
                    if isinstance(y, (int, float)) and isinstance(v, (int, float))
                    and not isinstance(y, bool) and not isinstance(v, bool))
    if not points:
        raise ValueError("今のスライド(Bond move)がありません")

    def f(x: float) -> float:
        if x <= points[0][0]:
            return points[0][1]
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x <= x1:
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
        return points[-1][1]

    return f


class BondContext(NamedTuple):
    store: object  # 開いた HistoricalStore
    trade_date: date
    base_date: date
    repo: float  # %
    mode: str
    slide_now: Callable[[float], float]  # 残存年数 → 今のスライド(bp)
    pillar_of: Callable[[date], str]  # 償還日 → グリッドのピラー


def _forward(jgb: bond.Jgb, simple_yield: float, spot_settle: date, settle: date, repo: float):
    spot = bond.price_from_simple_yield(jgb, simple_yield, spot_settle)
    fwd = bond.forward_price(jgb, spot, spot_settle, settle, repo)
    return fwd, pricer.forward_duration(jgb, fwd.dirty, settle)


def bond_option_row(code, option_type, strike, expiry, settle, face, premium_sen, bp_vol, slide_at_trade,
                    ctx: BondContext) -> list:
    """1行の BOND_OPT_HEADER の値。face: 額面(百万円、買い+)。slide_at_trade: 約定時のスライド(bp、空欄 = 0)。"""
    row: list = [""] * len(BOND_OPT_HEADER)
    code = str(code).strip().upper()
    kind = pricer.CALL if pricer.parse_option_type(option_type) == ql.Option.Call else pricer.PUT
    k = _number(strike, "Strike")
    te = _date(expiry, "Expiry")
    if te < ctx.trade_date:
        raise ValueError(f"Expired ({te})")
    se = bond.settlement_date(te, BOND_SPOT_LAG) if _is_blank(settle) else _date(settle, "Settle")
    h = _number(face, "Face")
    risk = bonds.bond_risk(ctx.store, bonds.BondPosition(code, 100.0), ctx.base_date)  # 基準日の引け・dP
    jgb = bond.Jgb(risk.coupon, risk.maturity)
    row[0] = ctx.pillar_of(risk.maturity)
    row[1] = risk.simple_yield
    spot_settle = bond.settlement_date(ctx.trade_date, BOND_SPOT_LAG)
    trade_yield = risk.simple_yield + (_optional(slide_at_trade, "Slide") or 0.0) / 100.0
    years = (risk.maturity - ctx.trade_date).days / 365.25
    now_yield = risk.simple_yield + ctx.slide_now(years) / 100.0
    row[2:4] = [trade_yield, now_yield]
    fwd_trade, dur = _forward(jgb, trade_yield, spot_settle, se, ctx.repo)
    row[4:6] = [fwd_trade.clean, dur.modified_duration]
    t = term.option_term(ctx.trade_date, te, ctx.mode)
    row[6] = t
    if _vol_source(premium_sen, bp_vol) == "premium":
        if t == 0:
            raise ValueError("満期日の当日は時間価値が無いので、Premiumからボラを逆算できません(Volを入れてください)")
        vol = pricer.implied_price_vol(kind, fwd_trade.clean, k, _number(premium_sen, "Premium") / 100.0, t)
    else:
        vol = _number(bp_vol, "Vol") * SQRT_DAYS * dur.modified_duration / 100.0
    row[7] = vol
    row[8] = vol * 100.0 / (SQRT_DAYS * dur.modified_duration)
    fwd_now, _ = _forward(jgb, now_yield, spot_settle, se, ctx.repo)
    g = pricer.black_greeks(kind, fwd_now.clean, k, vol, t)
    row[9] = g.delta * h * risk.dp / 100.0
    row[10] = g.gamma * h * risk.dp ** 2 / 100.0
    row[11] = g.vega * dur.modified_duration / 100.0 * h / 100.0
    row[12] = g.theta * h / 100.0
    return row


def bond_option_rows(rows: Sequence[tuple], ctx: BondContext) -> List[list]:
    """rows: [Bond, C/P, Strike, Expiry, Settle, Face (mn), Premium (sen), bp vol, Slide (bp)] の行。
    銘柄が空欄の行は空欄、エラーの行はMessageに理由。"""
    out = []
    for r in rows:
        r = tuple(r) + (None,) * (9 - len(r))
        if _is_blank(r[0]):
            out.append([""] * len(BOND_OPT_HEADER))
            continue
        try:
            out.append(bond_option_row(*r[:9], ctx))
        except Exception as e:  # 行ごとにメッセージを出して他の行は続ける
            out.append([""] * (len(BOND_OPT_HEADER) - 1) + [str(e)])
    return out


# ---------------------------------------------------------------------------
# スワップション
# ---------------------------------------------------------------------------

PAYER, RECEIVER, STRADDLE = "Payer", "Receiver", "Straddle"
_TYPES = {"P": PAYER, "PAY": PAYER, "PAYER": PAYER, "R": RECEIVER, "REC": RECEIVER, "RECEIVER": RECEIVER,
          "S": STRADDLE, "STR": STRADDLE, "STRADDLE": STRADDLE}


def parse_swaption_type(value) -> str:
    key = str(value or "").strip().upper()
    if key not in _TYPES:
        raise ValueError(f"TypeはPayer / Receiver / Straddleです: {value!r}")
    return _TYPES[key]


def bachelier(kind: str, forward: float, strike: float, stdev: float) -> float:
    """バシュリエの値(割引・年金なし。レートの単位はそろえて渡す)。stdev = σ√T(0なら本源的価値)。"""
    if kind == STRADDLE:
        return bachelier(PAYER, forward, strike, stdev) + bachelier(RECEIVER, forward, strike, stdev)
    if stdev <= 0:
        return max(forward - strike, 0.0) if kind == PAYER else max(strike - forward, 0.0)
    q = ql.Option.Call if kind == PAYER else ql.Option.Put
    return ql.bachelierBlackFormula(q, strike, forward, stdev, 1.0)


def implied_stdev(kind: str, forward: float, strike: float, value: float) -> float:
    """bachelier(kind, forward, strike, s) = value になる s(QuantLib の Brent)。本源的価値以下はエラー。"""
    intrinsic = bachelier(kind, forward, strike, 0.0)
    if value <= intrinsic:
        raise ValueError(f"プレミアムが本源的価値({intrinsic * 1e4:.4f}bp)以下なので、volを逆算できません")
    hi = max(abs(forward - strike), 1e-4) * 10 + value * 10
    return ql.Brent().solve(lambda s: bachelier(kind, forward, strike, s) - value, 1e-12, hi / 2, 1e-12, hi)


class SwaptionGreeks(NamedTuple):
    expiry: date
    start: date
    forward: float  # %(今のカーブ)
    days: float
    vol: float  # 営業日ベースのノーマルvol(bp/年)
    delta: float  # 百万円/bp(合計)
    gamma: float
    vega: float
    theta: float
    shape: Dict[str, float]  # 原資産のスワップ(想定元本1・固定受け)のピラーごとのデルタ(カーブのラベル)


def _swaption_terms(curves, expiry, tail, trade_date: date):
    if _is_blank(expiry):
        raise ValueError("Expiryが空欄です")
    if isinstance(expiry, str):  # 期間(「1Y」)。満期日 = 取引日 + 期間(翌営業日)、ブックのスワップションと同じ
        ex = swaption_convert.expiry_date(trade_date, expiry.strip().upper())
    else:
        ex = _date(expiry, "Expiry")
    if ex < trade_date:
        raise ValueError(f"Expired ({ex})")
    start = CALENDAR.advance(ql.Date.from_date(ex), SWAPTION_START_LAG, ql.Days).to_date()
    if _is_blank(tail):
        raise ValueError("Tailが空欄です")
    end = tail.strip().upper() if isinstance(tail, str) else _date(tail, "Tail")
    params = trades.trade_params(curves, trades.Trade(start, end, 1.0, "REC"))
    return ex, start, params


def swaption_greeks(curves, rows: Sequence[tuple], trade_date: date, mode: str) -> List[object]:
    """rows: [Expiry(1Y か日付), Tail(10Y か終了日), Type, Strike (%), Notional (mn), Premium (bp), Vol (bp/年),
    Fwd at trade (%)] の行 → 行ごとの SwaptionGreeks(空行はNone、エラーの行は例外オブジェクト)。"""
    parsed: List[object] = []
    jobs = []
    for r in rows:
        r = tuple(r) + (None,) * (8 - len(r))
        if _is_blank(r[0]) and _is_blank(r[1]):
            parsed.append(None)
            continue
        try:
            ex, start, params = _swaption_terms(curves, r[0], r[1], trade_date)
            parsed.append((r, ex, start, params))
            jobs.append(params)
        except Exception as e:  # 行ごとにメッセージを出して他の行は続ける
            parsed.append(e)
    shapes = iter(bucketed_deltas(curves, jobs) if jobs else [])
    out: List[object] = []
    for item in parsed:
        if not isinstance(item, tuple):
            out.append(item)
            continue
        r, ex, start, params = item
        shape = dict(next(shapes))
        try:
            out.append(_swaption_row(curves, r, ex, start, params, shape, trade_date, mode))
        except Exception as e:
            out.append(e)
    return out


def _swaption_row(curves, r, ex, start, params, shape, trade_date, mode) -> SwaptionGreeks:
    _, _, kind, strike, notional, premium, vol_in, fwd_trade = r
    kind = parse_swaption_type(kind)
    k = _number(strike, "Strike") / 100.0
    n = _number(notional, "Notional")
    res = price(curves.base, params)
    f_now = params.fix_rate / 100.0
    annuity = res.annuity  # 年(想定元本1、今のカーブ、Σ DF × dcf)
    days = term.remaining_days(trade_date, ex, mode=mode)
    if days < 0:
        raise ValueError(f"Expired ({ex})")
    if _vol_source(premium, vol_in) == "premium":
        if days == 0:
            raise ValueError("満期日の当日は時間価値が無いので、Premiumからvolを逆算できません(Volを入れてください)")
        if _is_blank(fwd_trade):
            raise ValueError("Premiumから逆算するには約定時のフォワード(Fwd at trade)が要ります")
        df_start = curves.base.curve.discount(ql.Date.from_date(start))
        value = _number(premium, "Premium") / 1e4 / (annuity / df_start)  # フォワード・プレミアム → レートの単位
        stdev = implied_stdev(kind, _number(fwd_trade, "Fwd at trade") / 100.0, k, value)
        vol = stdev * 1e4 / math.sqrt(days / TRADING_DAYS)
    else:
        vol = _number(vol_in, "Vol")
        stdev = vol / 1e4 * math.sqrt(days / TRADING_DAYS)
    a_bp = annuity * 1e-4  # 想定元本1あたりの金利1bpの価値
    mult = 2.0 if kind == STRADDLE else 1.0
    if stdev > 0:
        d = (f_now - k) / stdev
        pdf = math.exp(-0.5 * d * d) / math.sqrt(2 * math.pi)
        cdf = ql.CumulativeNormalDistribution()(d)
        dv = {PAYER: cdf, RECEIVER: cdf - 1.0, STRADDLE: 2 * cdf - 1.0}[kind]
        gamma = n * a_bp * mult * pdf / (stdev * 1e4)  # 1bp² あたり
        vega = n * a_bp * mult * pdf * math.sqrt(days / TRADING_DAYS)  # ノーマルvol 1bp(年率)あたり
    else:
        dv = {PAYER: float(f_now > k), RECEIVER: -float(f_now < k), STRADDLE: float(f_now > k) - float(f_now < k)}[kind]
        gamma = vega = 0.0
    later = vol / 1e4 * math.sqrt(max(days - 1.0, 0.0) / TRADING_DAYS)
    theta = n * annuity * (bachelier(kind, f_now, k, later) - bachelier(kind, f_now, k, stdev))
    return SwaptionGreeks(ex, start, params.fix_rate, days, vol, n * a_bp * dv, gamma, vega, theta, shape)


def split(g: SwaptionGreeks) -> Dict[str, List[float]]:
    """デルタ・ガンマを原資産のスワップのピラーごとのデルタの形で分ける(カーブのラベル → [デルタ, ガンマ])。"""
    total = sum(g.shape.values())
    if total == 0:
        raise ValueError("原資産のスワップのデルタが0なので、ピラーに分けられません")
    return {label: [g.delta * v / total, g.gamma * v / total] for label, v in g.shape.items()}


def swaption_row_values(g) -> list:
    """SwaptionGreeks / 例外 / None → SWAPTION_HEADER の1行。"""
    if g is None:
        return [""] * len(SWAPTION_HEADER)
    if isinstance(g, Exception):
        return [""] * (len(SWAPTION_HEADER) - 1) + [str(g)]
    return [g.expiry, g.start, g.forward, g.days, g.vol, g.vol / SQRT_DAYS, g.delta, g.gamma, g.vega, g.theta, ""]
