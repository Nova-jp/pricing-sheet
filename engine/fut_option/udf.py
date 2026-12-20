"""
国債先物オプションの板(FutOption.xlsm)のUDF。

■ ブックの使い方(docs/fut_option.md)
  - 別のExcelのインスタンスで開き、計算方法を「自動」にする(LiveScreen.xlsmと同じ形)。気配・先物の値はLSEGの
    アドインの RtGet で直接読み、値が届くたびにExcelが再計算する。ブックの名前が違うのでUDFサーバも別のプロセスに
    なり、手動計算のブック(BondOption・PositionSheet等)を待たせない。
  - 評価日は先頭のControlシートの TradeDate。気配で計算するUDFは今日だけを受け付ける(_live_date)。
  - 残存期間の数え方は Controlシートの TimeDecay(Continuous = 時刻で減らす / Daily = 日付だけ。
    engine/common/option/term.py)。残りの期間を使うUDF(FutOptBoard・FutOptTradeRisk・FutOptTrades)に引数で渡す。
  - bp volへの換算・合計などの四則演算はExcelの数式。UDFは限月の規則・残りの営業日数・気配→価格ボラ・CTD・DDだけ。

■ UDF(本体は engine/fut_option/board.py。JapanHolidays は engine/common/calendar_udf.py を FutOption.py が再エクスポート)
  FutOptBoard     : 板1つの、気配・先物・時刻で変わる計算(価格ボラ・残りの営業日数・CTDのDD)を1回で(volatile)
  FutOptTradeRisk : 約定の行(上部の3行)のDD・価格ボラ・グリークスを1回で(volatile)
  FutOptContract / FutOptRepo / FutOptCtd: 限月の規則、CTDを決めるレポの推定(TONA)、CTD(前日の引け、上書き可)。
      日中に変わらない(再計算されない)ので別のまま
  FutOptTrades : 今日の最後の約定の時刻・値・枚数と、約定時の先物・価格ボラ(LSEGのティックの履歴。日中のUDFから
                 LSEGを読む例外。docs/decisions.md)
"""

import datetime
from datetime import date, timedelta
from typing import Dict, List

import xlwings as xw

from engine.common import bond, futures_ctd, tick_source, udf_common
from engine.common.option import term
from engine.common.option.bond import pricer
from engine.fut_option import board


def _date(value, name: str) -> date:
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if udf_common._is_blank(value):
        raise ValueError(f"{name}が空です")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return udf_common._to_date(value)  # Excelのシリアル値
    raise ValueError(f"{name}は日付です: {value!r}")


def _number(value, name: str) -> float:
    if udf_common._is_blank(value) or isinstance(value, bool):
        raise ValueError(f"{name}が空です")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}は数値です: {value!r}") from None


def _jgb(coupon, maturity) -> bond.Jgb:
    return bond.Jgb(_number(coupon, "利率"), _date(maturity, "償還日"))


def _live_date(trade_date) -> date:
    """気配(ライブ)で計算するUDFの取引日。空欄・未来日・過去日はエラー(気配は今の値なので、過去の評価日と混ぜない)。"""
    d = udf_common._required_date(trade_date, "取引日(TradeDate)")
    if d != udf_common._today():
        raise ValueError(f"FutOptは今の気配で計算します。取引日を今日にしてください: {d}")
    return d


def _price(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{name}が数値ではありません: {value!r}")
    return float(value)


@xw.func
def FutOptContract(option_month) -> List[list]:
    """
    先物オプションの限月 → 縦に [Underlying(原資産の先物のRIC。1・2月限は3月限), Expiry(取引最終日 = 限月の前月の
    最終営業日), Delivery(原資産の先物の受渡日 = CTDの先渡複利の起点)]。option_month: 限月の月の日付(日は使わない)。
    暦だけで決まる(大阪取引所の規則)ので日付を受け取らない。
    """
    d = udf_common._to_date(option_month)
    if d is None:
        raise ValueError(f"限月(Option month)を日付で入れてください(例 2026-12): {option_month!r}")
    c = board.contract(d)
    return [[c.underlying], [c.expiry], [c.delivery]]


def _risk(coupon, maturity, forward_dirty, delivery, risk_start) -> pricer.ForwardDuration:
    """CTDの [先渡複利(%), DD, MD, d²P/dy²]。利回りは先物の受渡日(delivery)起点の先渡dirty(先物 × CF + 受渡日の
    経過利子)から、DD・MD・CXはその利回りのまま risk_start(取引最終日の翌営業日)起点。先物を「持った日のCTDの現物」と
    みなす取り決め(docs/decisions.md の「国債先物のデュレーション」)。"""
    return pricer.futures_option_duration(
        _jgb(coupon, maturity), _number(forward_dirty, "先渡dirty"), _date(delivery, "先物の受渡日"),
        _date(risk_start, "リスクの起点"),
    )


def _bus_days(expiry, mode: str) -> float:
    """取引最終日までの残りの営業日数(mode: Continuous = 15時まで、今の時刻で日中の残りも減る / Daily = 今日の翌営業日から
    取引最終日までの営業日数。取引最終日の当日は0 = 時間価値なし)。T = この値 / 252。"""
    return term.remaining_days(udf_common._now(), _date(expiry, "取引最終日(Expiry)"), mode=mode)


def _cell(v):
    return "" if v is None else v


@xw.func(volatile=True)
@xw.arg("strikes", ndim=1)
@xw.arg("call_bids", ndim=1)
@xw.arg("call_asks", ndim=1)
@xw.arg("put_bids", ndim=1)
@xw.arg("put_asks", ndim=1)
def FutOptBoard(futures, strikes, call_bids, call_asks, put_bids, put_asks, coupon, maturity, forward_dirty,
                delivery, risk_start, expiry, time_decay, trade_date) -> List[list]:
    """
    板1つの、気配・先物・時刻で変わる計算をまとめて1回で返す(自動計算のブックでExcel⇔Pythonの往復を減らすため)。
    行はストライクごとに [Call vol Bid, Call vol Ask, Put vol Bid, Put vol Ask, Bus days, Fwd yield, DD, MD, CX]。
      - 価格ボラ: Black式(割引なし)、%/年。気配が無い・本質的価値以下のセルは空欄。
      - Bus days(取引最終日の15時までの残りの営業日数)・CTDの先渡複利・DD・MD・CX は板で1つなので1行目だけ。
        DD等の起点は risk_start(取引最終日の翌営業日)、利回りは delivery(先物の受渡日)起点の先渡dirtyから。
    futures: 先物の値(Futures used)。strikes・call_bids…put_asks: 縦の範囲(行をそろえる)。coupon・maturity: CTD。
    今の時刻で残りの期間が減るので volatile。time_decay: TimeDecay(残存期間の数え方)。trade_date: TradeDate(今日だけ)。
    bp volへの換算はシートの式。
    """
    _live_date(trade_date)
    days = _bus_days(expiry, term.parse_mode(time_decay))
    if days < 0:
        raise ValueError("取引最終日を過ぎています")
    rows = board.board_rows(
        _price(futures, "先物の値"), strikes or [], call_bids or [], call_asks or [], put_bids or [], put_asks or [],
        _risk(coupon, maturity, forward_dirty, delivery, risk_start), days,
    )
    return [[_cell(v) for v in row] for row in rows] or [[""]]


def _rows(*columns) -> List[tuple]:
    cols = [list(c) if isinstance(c, (list, tuple)) else [c] for c in columns]
    n = len(cols[0])
    if any(len(c) != n for c in cols):
        raise ValueError(f"約定の行の範囲の行数をそろえてください: {[len(c) for c in cols]}")
    return list(zip(*cols))


@xw.func(volatile=True)
@xw.arg("option_types", ndim=1)
@xw.arg("strikes", ndim=1)
@xw.arg("premiums", ndim=1)
@xw.arg("futures", ndim=1)
@xw.arg("coupons", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("forward_dirties", ndim=1)
@xw.arg("deliveries", ndim=1)
@xw.arg("risk_starts", ndim=1)
@xw.arg("expiries", ndim=1)
def FutOptTradeRisk(option_types, strikes, premiums, futures, coupons, maturities, forward_dirties, deliveries,
                    risk_starts, expiries, time_decay, trade_date) -> List[list]:
    """
    約定の行(上部の3行)をまとめて1回で返す。行ごとに [Fwd yield, DD, MD, CX, Price vol, Delta, Gamma, Vega, Theta,
    Bus days, Message](額面100円あたり、先物の価格についての微分。ベガは価格ボラ1%、セータは1営業日)。
    プレミアムからBlack式(割引なし)の価格ボラを逆算し、そのボラでのグリークス。DD等は FutOptBoard と同じ。
    種類・ストライク・プレミアムのどれかが空欄の行は空欄。行の誤りは空欄にして Message に理由を出す。
    今の時刻で残りの期間が減るので volatile。time_decay: TimeDecay(残存期間の数え方)。trade_date: TradeDate(今日だけ)。
    百万円・枚数への換算はシートの式。
    """
    _live_date(trade_date)
    mode = term.parse_mode(time_decay)
    out = []
    for kind, k, prem, f, c, m, dirty, dlv, start, exp in _rows(
            option_types, strikes, premiums, futures, coupons, maturities, forward_dirties, deliveries,
            risk_starts, expiries):
        if any(udf_common._is_blank(v) for v in (kind, k, prem)):
            out.append([""] * board.TRADE_COLUMNS)
            continue
        try:
            row = board.trade_row(kind, _price(k, "ストライク"), _price(prem, "プレミアム"), _price(f, "先物の値"),
                                  _risk(c, m, dirty, dlv, start), _bus_days(exp, mode))
        except Exception as e:  # noqa: BLE001  行の誤りはその行のMessageに出す
            row = [""] * (board.TRADE_COLUMNS - 1) + [str(e)]
        out.append(row)
    return out or [[""] * board.TRADE_COLUMNS]


@xw.func
def FutOptRepo(trade_date) -> List[list]:
    """
    CTDを決めるときのレポの推定(%)。縦に [Rate, Step start(その段の最初の日), TONA as of(使った実績の最後の日)]。
    取引日より前のTONA実績(DB)から作った段(FutBasisシートの自動の段と同じ。engine/common/futures_ctd.py)の、
    最後の実績の日の値。シートでは手入力(Override)があればそちらを使う(式で選ぶ)。
    """
    d = udf_common._required_date(trade_date, "取引日(TradeDate)")
    r = futures_ctd.tona_repo(udf_common._db_fixings(), d - timedelta(days=1))
    return [[r.rate], [r.step_start], [r.as_of]]


_ctd_cache: Dict[tuple, board.Ctd] = {}


@xw.func
def FutOptCtd(underlying, repo, ctd_override, trade_date) -> List[list]:
    """
    原資産の先物のCTD。縦に [Base date(取引日より前で直近の清算値の日), Settle(その日の清算値), CTD(銘柄コード),
    Coupon(%), Maturity, CF]。基準日の受渡適格銘柄のうちネットベーシス最小(PositionSheetと同じ定義)。
    日中は固定(前日の引けで決める)。underlying: 原資産の先物のRIC(FutOptContract の Underlying)。repo: レポ(%)。
    ctd_override: 銘柄コード(例 JB373)を入れるとその銘柄を使う(受渡適格でなければエラー)。空欄なら上の定義。
    """
    d = udf_common._required_date(trade_date, "取引日(TradeDate)")
    if udf_common._is_blank(underlying):
        raise ValueError("原資産の先物(Underlying)が空です")
    rate = _number(repo, "Repo")
    override = "" if udf_common._is_blank(ctd_override) else str(ctd_override).strip().upper()
    with udf_common._historical_store() as store:
        key = (str(underlying).strip().upper(), d, rate, override, udf_common._db_version(store))
        if key not in _ctd_cache:
            _ctd_cache[key] = board.ctd(store, underlying, d, rate, override)
    c = _ctd_cache[key]
    return [[c.base_date], [c.settle], [c.code], [c.coupon], [c.maturity], [c.conversion_factor]]


# 約定時刻・約定時のボラ。出来高が変わった行だけLSEGを読む(キー: RIC・出来高・取引日)。エラーの行は少し後に読み直す
_TRADE_RETRY = timedelta(seconds=60)
_trade_cache: Dict[tuple, tuple] = {}
_BLANK_TRADE = ["", "", "", "", "", ""]


def _trade_row(option_type, strike: float, ric: str, futures_ric: str, expiry: date, d: date, mode: str) -> list:
    since = datetime.datetime.combine(board.previous_business_day(d), board.NIGHT_SESSION_START)
    trade = tick_source.last_trade(ric, since, udf_common._now())
    if trade is None:
        return ["", "", "", "", "", f"No trade since {since:%Y-%m-%d %H:%M}"]
    fut_trade = tick_source.last_trade_at(futures_ric, trade.time, since)
    if fut_trade is None:
        return [trade.time, trade.price, _blank_if_none(trade.size), "", "", "No futures trade before the trade time"]
    fut = fut_trade.price
    days = term.remaining_days(trade.time, expiry, mode=mode)
    vol = board.trade_vol(option_type, fut, strike, trade.price, days / term.TRADING_DAYS)
    if vol is not None:
        message = ""
    elif days <= 0:
        message = "No vol (expiry day, no time value)"
    else:
        message = "No vol (premium at or below intrinsic)"
    return [trade.time, trade.price, _blank_if_none(trade.size), fut, _blank_if_none(vol), message]


def _blank_if_none(value):
    return "" if value is None else value


@xw.func
@xw.arg("strikes", ndim=1)
@xw.arg("rics", ndim=1)
@xw.arg("volumes", ndim=1)
def FutOptTrades(option_type, strikes, rics, volumes, futures_ric, expiry, time_decay, trade_date) -> List[list]:
    """
    行ごとの、今日の最後の約定の [Time(JST), Price, Size, Futures(約定の直前の先物の約定値), Price vol(%/年), Message]。
    LSEGのティックの履歴を読む(engine/common/tick_source.py。前営業日の夜間取引の始まりから今まで)。今日の出来高
    (volumes、RtGetの ACVOL_1)が0・空欄の行は読まずに空欄。出来高が変わった行だけ読み直す(それ以外は前の結果)。
    価格ボラは約定時の先物と残りの営業日数(約定時刻から数える。数え方は time_decay = TimeDecay)でBlack式(割引なし)から逆算。
    bp volへの換算はシートの式(板と同じ Fwd clean・DD)。行の誤りはその行の Message に出す。
    strikes・rics・volumes: 縦の範囲(行をそろえる)。futures_ric: 原資産の先物のRIC。trade_date: TradeDate(今日だけ)。
    """
    d = _live_date(trade_date)
    mode = term.parse_mode(time_decay)
    exp = _date(expiry, "取引最終日(Expiry)")
    pricer.parse_option_type(option_type)
    if udf_common._is_blank(futures_ric):
        raise ValueError("原資産の先物のRICが空です")
    fric = str(futures_ric).strip()
    strikes, rics, volumes = list(strikes or []), list(rics or []), list(volumes or [])
    if not (len(strikes) == len(rics) == len(volumes)):
        raise ValueError(f"ストライク・RIC・出来高の行数をそろえてください: {len(strikes)}, {len(rics)}, {len(volumes)}")
    now = udf_common._now()
    out = []
    for k, ric, volume in zip(strikes, rics, volumes):
        strike, vol = board.quote(k), board.quote(volume)
        if strike is None or vol is None or udf_common._is_blank(ric):
            out.append(list(_BLANK_TRADE))
            continue
        key = (str(ric).strip().upper(), vol, fric.upper(), d, mode)
        hit = _trade_cache.get(key)
        if hit is None or (hit[1] and now - hit[0] > _TRADE_RETRY):
            try:
                row, failed = _trade_row(option_type, strike, str(ric).strip(), fric, exp, d, mode), False
            except Exception as e:  # noqa: BLE001  LSEGの失敗はその行のMessageに出す
                row, failed = ["", "", "", "", "", f"LSEG: {e}"], True
            _trade_cache[key] = hit = (now, failed, row)
        out.append(list(hit[2]))
    return out or [list(_BLANK_TRADE)]
