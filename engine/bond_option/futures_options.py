"""
長期国債先物オプションの板のボラ(BondOption.xlsm のFutOptシート。計算方法は手動+F9)。

気配(Bid・Ask、LSEGの BID・ASK)をストライクごとに、Black式(割引なし)の価格ボラ(%/年)に直す。
定義はPositionSheetの国債先物オプションと同じ(pricer.implied_price_vol。アメリカン型をヨーロピアンで近似):
  - 先物の価格 F = シートで決めた先物の値(既定は先物のMid)。
  - 期間 T = 取引最終日の15時までの残りの営業日数 / 252(engine/common/option/term.py。日中も減る)。
限月の規則(原資産・取引最終日・受渡日)は engine/common/jgb_futures.py。RICの組み立てはシートの数式。

■ 利回りのボラ(bp vol)への換算(式はシート。docs/bond_option.md の「FutOpt」)
  先物 ≈ CTDの先渡clean ÷ 交換係数(CF)とみなし、CTDのDDで価格ボラを利回りのボラに直す:
    bp vol(bp/営業日)= 価格ボラ(%)× F × CF / DD / √252
  DDの起点はオプションの取引最終日の翌営業日(行使で持つ先物を、その日のCTDの現物とみなす。現物オプションの
  「行使後の受渡日」と同じ軸。docs/decisions.md の「先物のデュレーション」)。利回りは先物の受渡日起点の先渡複利。
  ここで作るのはCTD(前日の引けで決めて1日固定。engine/common/futures_ctd.py)まで。先渡clean = F × CF・
  受渡日の経過利子・先渡dirty・DDの起点はシートの式、DDは FutOptRisk(pricer.futures_option_duration)。
"""

from datetime import date
from typing import List, NamedTuple, Optional, Sequence

from engine.common import futures_ctd, jgb_futures
from engine.common.option.bond import pricer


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


def ctd(store, underlying, trade_date: date, repo: float) -> Ctd:
    """原資産の先物(RIC "JGBZ6" か限月 "2026-12")のCTD(取引日より前で直近の清算値の日の引けで決める。日中は固定)。"""
    fut = jgb_futures.Contract.parse(underlying)
    found = futures_ctd.settle_before(store.fut_settles(), fut, trade_date)
    if found is None:
        raise ValueError(f"{fut.label}限の{trade_date}より前の清算値がDBにありません(朝バッチ)")
    base, settle = found
    row = futures_ctd.ctd_row(store, fut, settle, base, repo)
    return Ctd(base, settle, row.code, row.coupon, row.maturity, row.conversion_factor)


def _quote(value) -> Optional[float]:
    """気配の値。数値でない(RtGetの空欄・エラー表示)・0以下は None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _vol(option_type, forward: float, strike: float, premium: Optional[float], t: float) -> Optional[float]:
    """気配が無い・本源的価値以下(ボラが無い)ときは None。"""
    if premium is None:
        return None
    try:
        return pricer.implied_price_vol(option_type, forward, strike, premium, t)
    except (ValueError, RuntimeError):
        return None


def vol_rows(option_type, forward: float, strikes: Sequence, bids: Sequence, asks: Sequence,
             t: float) -> List[List[Optional[float]]]:
    """ストライクごとの [Bid のボラ, Ask のボラ](%/年)。ストライクが空欄の行・ボラが無いセルは None。"""
    pricer.parse_option_type(option_type)
    if not (len(strikes) == len(bids) == len(asks)):
        raise ValueError(f"ストライク・Bid・Askの行数をそろえてください: {len(strikes)}, {len(bids)}, {len(asks)}")
    if t <= 0:
        raise ValueError("取引最終日を過ぎています")
    out = []
    for k, bid, ask in zip(strikes, bids, asks):
        strike = _quote(k)
        if strike is None:
            out.append([None, None])
            continue
        out.append([_vol(option_type, forward, strike, _quote(bid), t),
                    _vol(option_type, forward, strike, _quote(ask), t)])
    return out
