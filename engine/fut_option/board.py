"""
長期国債先物オプションの板のボラ(FutOption.xlsm のFutOptシート。別のExcelのインスタンスで自動計算)。

気配(Bid・Ask、LSEGの BID・ASK)をストライクごとに、Black式(割引なし)の価格ボラ(%/年)に直す。
定義はPositionSheetの国債先物オプションと同じ(pricer.implied_price_vol。アメリカン型をヨーロピアンで近似):
  - 先物の価格 F = シートで決めた先物の値(既定は先物のMid)。
  - 期間 T = 取引最終日の15時までの残りの営業日数 / 252(engine/common/option/term.py。日中も減る)。
    T = 0(Daily の取引最終日の当日、Continuous の15時)は時間価値なし: ボラは逆算できないので空欄、グリークスは
    本源的価値のもの(デルタはITMなら±1・OTMなら0、ガンマ・ベガ・セータは0。pricer.black_greeks)。
限月の規則(原資産・取引最終日・受渡日)は engine/common/jgb_futures.py。RICの組み立てはシートの数式。

■ 利回りのボラ(bp vol)への換算(式はシート。docs/fut_option.md)
  先物 ≈ CTDの先渡clean ÷ 交換係数(CF)とみなし、CTDのDDで価格ボラを利回りのボラに直す:
    bp vol(bp/営業日)= 価格ボラ(%)× F × CF / DD / √252
  DDの起点はオプションの取引最終日の翌営業日(行使で持つ先物を、その日のCTDの現物とみなす。現物オプションの
  「行使後の受渡日」と同じ軸。docs/decisions.md の「先物のデュレーション」)。利回りは先物の受渡日起点の先渡複利。
  ここで作るのはCTD(前日の引けで決めて1日固定。engine/common/futures_ctd.py)、残りの期間、DD
  (pricer.futures_option_duration)、価格ボラとグリークス。先渡clean = F × CF・受渡日の経過利子・先渡dirty・DDの起点・
  bp volへの換算はシートの式。

■ 再計算の回数(自動計算のブックなので、Excel⇔Pythonの往復の回数で重さが決まる)
  気配・先物・時刻で変わる計算は、板1つにつき board_rows を1回(FutOptBoard)、約定の行は全部で trade_rows を1回
  (FutOptTradeRisk)にまとめる。限月・CTD・レポは日中に変わらないので別のUDFのまま。
"""

from datetime import date, time
from typing import List, NamedTuple, Optional, Sequence

import QuantLib as ql

from engine.common import futures_ctd, jgb_futures
from engine.common.conventions import CALENDAR
from engine.common.option.bond import pricer
from engine.common.option.term import TRADING_DAYS


NIGHT_SESSION_START = time(15, 30)  # 約定を探す起点(前営業日の日中の引けの後。夜間取引はその後に始まり、今日の取引日に入る)


def previous_business_day(d: date) -> date:
    return CALENDAR.advance(ql.Date.from_date(d), -1, ql.Days).to_date()


class Contract(NamedTuple):
    underlying: str  # 原資産の先物のRIC(JGBZ6)
    expiry: date  # 取引最終日
    delivery: date  # 原資産の先物の受渡日(CTDの先渡複利の起点)


def contract(option_month: date) -> Contract:
    """限月(その月の日付)→ 原資産の先物のRIC、取引最終日、先物の受渡日(暦だけで決まる)。"""
    y, m = option_month.year, option_month.month
    fut = jgb_futures.option_underlying(y, m)
    return Contract(fut.ric(True), jgb_futures.option_last_trade_date(y, m), jgb_futures.delivery_date(fut))


class Ctd(NamedTuple):
    base_date: date  # CTDを決めた日(取引日より前で直近の清算値の日)
    settle: float  # その日の先物の清算値
    code: str
    coupon: float  # %
    maturity: date
    conversion_factor: float


def ctd(store, underlying, trade_date: date, repo: float, override=None) -> Ctd:
    """原資産の先物(RIC "JGBZ6" か限月 "2026-12")のCTD(取引日より前で直近の清算値の日の引けで決める。日中は固定)。
    override: 銘柄コード(例 "JB373")を入れると、ネットベーシスで決めずにその銘柄を使う(受渡適格でなければエラー)。
    清算値・基準日は同じ(引けのCTDの入れ替わりを、日中に手で先取りするため)。"""
    fut = jgb_futures.Contract.parse(underlying)
    found = futures_ctd.settle_before(store.fut_settles(), fut, trade_date)
    if found is None:
        raise ValueError(f"{fut.label}限の{trade_date}より前の清算値がDBにありません(朝バッチ)")
    base, settle = found
    code = "" if override is None else str(override).strip().upper()
    if not code:
        row = futures_ctd.ctd_row(store, fut, settle, base, repo)
        return Ctd(base, settle, row.code, row.coupon, row.maturity, row.conversion_factor)
    bonds = {b.code.upper(): b for b in store.jgb_master(base)}
    b = bonds.get(code)
    if b is None:
        raise ValueError(f"CTD override の銘柄 {code} がDBの銘柄情報にありません")
    if not jgb_futures.is_deliverable(b.code, b.maturity, fut):
        raise ValueError(f"CTD override の銘柄 {code} は{fut.label}限の受渡適格銘柄ではありません")
    return Ctd(base, settle, b.code, b.coupon, b.maturity, jgb_futures.conversion_factor(b.coupon, b.maturity, fut))


def greeks(option_type, futures: float, strike: float, premium: float, t: float) -> List[float]:
    """プレミアム(額面100円あたり)→ [価格ボラ(%/年), デルタ, ガンマ, ベガ(価格ボラ1%), セータ(1営業日)]。
    デルタ・ガンマは先物の価格について(先物1枚 = 先物の額面1億円あたり。先物の枚数への換算はそのまま、
    金利1bpへの換算はシートで DD / CF を掛ける)。本源的価値以下のプレミアムはエラー。
    t = 0 はボラを None(逆算できない)にし、本源的価値のグリークス(ボラに依らない)を返す。"""
    if t == 0:
        g = pricer.black_greeks(option_type, futures, strike, 0.0, 0.0)
        return [None, g.delta, g.gamma, g.vega, g.theta]
    vol = pricer.implied_price_vol(option_type, futures, strike, premium, t)
    g = pricer.black_greeks(option_type, futures, strike, vol, t)
    return [vol, g.delta, g.gamma, g.vega, g.theta]


def quote(value) -> Optional[float]:
    """気配の値。数値でない(RtGetの空欄・エラー表示)・0以下は None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def trade_vol(option_type, forward: float, strike: float, premium: Optional[float], t: float) -> Optional[float]:
    """気配が無い・本源的価値以下・t = 0(満期日の当日。ボラが無い)ときは None。"""
    if premium is None:
        return None
    try:
        return pricer.implied_price_vol(option_type, forward, strike, premium, t)
    except (ValueError, RuntimeError):
        return None


def board_rows(forward: float, strikes: Sequence, call_bids: Sequence, call_asks: Sequence, put_bids: Sequence,
               put_asks: Sequence, risk: pricer.ForwardDuration, bus_days: float) -> List[list]:
    """板1つの [Call vol Bid, Call vol Ask, Put vol Bid, Put vol Ask, Bus days, Fwd yield, DD, MD, CX](行はストライク)。
    Bus days 以降(板で1つの値)は1行目だけに入れ、2行目からは None。ボラが無いセル・ストライクが空欄の行は None。"""
    t = bus_days / TRADING_DAYS
    calls = vol_rows("Call", forward, strikes, call_bids, call_asks, t)
    puts = vol_rows("Put", forward, strikes, put_bids, put_asks, t)
    if not (len(calls) == len(puts)):
        raise ValueError(f"コール・プットの行数をそろえてください: {len(calls)}, {len(puts)}")
    head = [bus_days, *risk]
    return [c + p + (head if i == 0 else [None] * len(head)) for i, (c, p) in enumerate(zip(calls, puts))]


TRADE_COLUMNS = 11  # trade_row の列数(下の docstring)
EXPIRY_DAY_MESSAGE = "Expiry day: no time value (no vol, intrinsic greeks)"


def trade_row(option_type, strike: float, premium: float, forward: float, risk: pricer.ForwardDuration,
              bus_days: float) -> list:
    """約定1行の [Fwd yield, DD, MD, CX, Price vol, Delta, Gamma, Vega, Theta, Bus days, Message]。
    Messageはふつう空文字。残りが0(満期日の当日)は Price vol を空欄にし、Messageにその旨を出す。"""
    if bus_days < 0:
        raise ValueError("取引最終日を過ぎています")
    g = greeks(option_type, forward, strike, premium, bus_days / TRADING_DAYS)
    message = "" if g[0] is not None else EXPIRY_DAY_MESSAGE
    return [*risk, "" if g[0] is None else g[0], *g[1:], bus_days, message]


def vol_rows(option_type, forward: float, strikes: Sequence, bids: Sequence, asks: Sequence,
             t: float) -> List[List[Optional[float]]]:
    """ストライクごとの [Bid のボラ, Ask のボラ](%/年)。ストライクが空欄の行・ボラが無いセルは None。"""
    pricer.parse_option_type(option_type)
    if not (len(strikes) == len(bids) == len(asks)):
        raise ValueError(f"ストライク・Bid・Askの行数をそろえてください: {len(strikes)}, {len(bids)}, {len(asks)}")
    if t < 0:
        raise ValueError("取引最終日を過ぎています")
    out = []
    for k, bid, ask in zip(strikes, bids, asks):
        strike = quote(k)
        if strike is None:
            out.append([None, None])
            continue
        out.append([trade_vol(option_type, forward, strike, quote(bid), t),
                    trade_vol(option_type, forward, strike, quote(ask), t)])
    return out
