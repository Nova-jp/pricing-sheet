"""
現物オプション・プライサー(BondOption.xlsm)のUDF。

Excelの式では書きにくいものだけをUDFにし、それ以外(受渡日・営業日数・単利⇔単価・経過利子・先渡価格・
ストライク・ボラの選択・価格ボラ・銭への換算)はExcelの式で計算する。不具合のときもセルに値を
手で入れれば残りが計算されるように、UDFは銘柄コードではなく利率・償還日のセルの値を受け取る。

  (ValuationDate・DbStamp・DataStatus は全ブック共通の engine/common/status_udf.py。BondOption.py が再エクスポートする)
  JgbMaster        : 全銘柄の [銘柄コード, 利率, 償還日, 引け値の単利, 引けの日付, RIC, ISIN](Bondsシート)
  JapanHolidays    : 日本の祝日(土日を除く)の一覧(Holidaysシート。WORKDAY・NETWORKDAYSに渡す)
  JgbForwardRisk   : [先渡複利, 先渡DD, 先渡MD, 先渡のd²P/dy²](F7・F8・F12。利回りの解の探索とQuantLibの
                     デュレーション・コンベクシティ)
  SwaptionVol      : スワップションのノーマルvol(bp/年)を満期×テナーで補間
  BlackPremium     : プレミアム(額面100円あたりの円、割引なし)(F10)
  ItmBuyWriteStrike: ITMバイライトのストライク(ストライク+プレミアム=購入単価、F11)
  OptionTermTable  : 全行の期間T(満期までの営業日数/252。engine/common/option/term.py)
  OptionMarketTable / ItmBuyWriteTable / PremiumTable:
                     上の3つ(先渡リスク+ボラの補間、ITMBW、プレミアム)の表版。シートはこちらを使い、全行を
                     1回で計算する(1セルごとの往復を減らすため。本体は table.py)。1行用は単独の確認用に残す
  RangeForwardTable: RangeFwdシートの全行の、解く脚(Call/Put)のストライク(ネットの受け取り=指定の値、既定0)
  GreeksTable      : 全行のBlack式のデルタ・ガンマ・ベガ・セータ(額面100円あたりの円。金利1bp・ノーマルvol 1bp・
                     銭への換算はシートの式)
  VolRatioTable    : 全行の現物とスワップのヒストリカル・ボラとその比(Vol ratio。本体は hv.py)
  FutOptContract / FutOptBusDays / FutOptVol / FutOptRepo / FutOptCtd:
                     国債先物オプションの板(FutOptシート): 限月の規則、残りの営業日数、気配→価格ボラ、
                     CTDを決めるレポの推定(TONA)、CTD(前日の引け)。bp volへの換算はシートの式
                     (engine/bond_option/futures_options.py)
式の詳細とシートの構成は docs/bond_option.md。

■ データ
  銘柄情報・引け値は朝のバッチ(python -m engine.common.morning_batch)がLSEGから data/historical.db に
  保存したものを読むだけ。ボラはフィード(live_feed.toml の "vol")を LiveQuotes("vol") で読んだ範囲を渡す。
  計算方法は「手動」+F9。評価日はControlシートのTradeDate(空欄・未来日はエラー)。TODAY()は使わない。
"""

from datetime import date, timedelta
from typing import Dict, List, Optional

import QuantLib as ql
import xlwings as xw

from engine.bond_option import futures_options, table
from engine.bond_option.table import as_date as _date, as_number as _number
from engine.common import bond, futures_ctd, udf_common
from engine.common.conventions import CALENDAR
from engine.common.option import term
from engine.common.option.bond import hv, pricer, vol


def _jgb(coupon, maturity) -> bond.Jgb:
    return bond.Jgb(_number(coupon, "利率"), _date(maturity, "償還日"))


def _blank_if_none(value):
    return "" if value is None else value


@xw.func
def JgbMaster(valuation_date=None) -> List[list]:
    """全銘柄(償還日の順)の [銘柄コード, 利率(%), 償還日, 引け値の単利(%), 引けの日付, RIC, ISIN]。
    引け値は評価日以前で直近のもの。無ければ空欄。評価日の空欄・未来日はエラー。"""
    as_of = udf_common._required_date(valuation_date)
    with udf_common._historical_store() as store:
        rows = store.jgb_master(as_of)
    if not rows:
        raise ValueError("JGBの銘柄がDBにありません(python -m engine.common.morning_batch でLSEGから取得してください)")
    return [
        [r.code, r.coupon, r.maturity, _blank_if_none(r.close_yield), _blank_if_none(r.close_date), r.ric, r.isin]
        for r in rows
    ]


@xw.func
def JapanHolidays(start_date, end_date) -> List[list]:
    """start_date〜end_date の日本の祝日(土日に当たるものは除く、ql.Japan())を縦に並べる。
    引数名に end は使えない(VBAの予約語 End と衝突し、xlwingsのラッパーがコンパイルできない)。"""
    first, last = _date(start_date, "開始日"), _date(end_date, "終了日")
    if last < first:
        raise ValueError(f"終了日 {last} が開始日 {first} より前です")
    days = ql.Calendar.holidayList(CALENDAR, ql.Date.from_date(first), ql.Date.from_date(last), False)
    return [[d.to_date()] for d in days] or [[""]]


@xw.func
def JgbForwardRisk(coupon, maturity, forward_dirty, forward_settle) -> List[list]:
    """[先渡複利(%), 先渡DD, 先渡MD, 先渡のd²P/dy²(利回り1%の2乗あたり)](横にスピル)。
    forward_dirty は先渡dirty、forward_settle は行使後の受渡日。単独の確認用(FutOptシートは FutOptRisk)。"""
    d = pricer.forward_duration(
        _jgb(coupon, maturity), _number(forward_dirty, "先渡dirty"), _date(forward_settle, "行使後の受渡日"),
    )
    return [list(d)]


@xw.func
@xw.arg("vol_range", ndim=2)
def SwaptionVol(vol_range, trade_date, expiry, maturity) -> float:
    """スワップションのATMノーマルvol(bp/年)を、満期(取引日→オプション満期)×テナー(満期→償還日)で補間。
    vol_range: LiveQuotes("vol") 等の [銘柄(1Mx10Y), RIC, 値, …] の範囲(1列目と3列目を使う。[銘柄, 値] の2列も可)。"""
    rows = [list(r) for r in (vol_range or []) if r is not None]
    return vol.bond_option_vol(
        rows, udf_common._required_date(trade_date), _date(expiry, "満期"), _date(maturity, "償還日"),
    )


@xw.func
def BlackPremium(option_type, forward, strike, price_vol, term) -> float:
    """プレミアム(額面100円あたりの円、割引なし)。銭はExcel側で×100。"""
    return pricer.black_premium(
        option_type, _number(forward, "先渡価格"), _number(strike, "ストライク"),
        _number(price_vol, "価格ボラ"), _number(term, "期間"),
    )


@xw.func
def ItmBuyWriteStrike(forward, target, price_vol, term) -> float:
    """ITMバイライトのストライク単価(小数3桁で切り捨て)。ストライク + コールのプレミアム = target。
    forward=先渡clean、target=購入単価(スポット単価)、price_vol=価格ボラ(%/年)、term=T。"""
    return pricer.itm_buy_write_strike(
        _number(forward, "先渡価格"), _number(target, "購入単価"), _number(price_vol, "価格ボラ"),
        _number(term, "期間"),
    )


# ---- 表UDF(Optionシートの全行を1回で計算する。本体は table.py) ----

@xw.func(volatile=True)
@xw.arg("bonds", ndim=1)
@xw.arg("expiries", ndim=1)
def OptionTermTable(bonds, expiries, trade_date) -> List[list]:
    """全行の期間T(年、満期日の15時までの残りの営業日数/252)の縦1列。引数は同じ行数の列の範囲(銘柄・満期)と取引日。
    取引日が今日なら今の時刻で数える(日中の残りが減っていくので volatile。F9のたびに数え直す)。
    銘柄が空欄の行は空欄。計算できない行は理由の文字列。"""
    return table.term_table(bonds, expiries, udf_common._valuation_moment(trade_date))


@xw.func(volatile=True)
@xw.arg("bonds", ndim=1)
@xw.arg("coupons", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("forward_dirty", ndim=1)
@xw.arg("forward_settle", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("vol_range", ndim=2)
def OptionMarketTable(
    bonds, coupons, maturities, forward_dirty, forward_settle, expiries, vol_range, trade_date,
) -> List[list]:
    """全行の [先渡複利(%), 先渡DD, 先渡MD, 先渡のd²P/dy², ノーマルvol(bp/年、補間), message]
    (JgbForwardRisk・SwaptionVolの表版)。
    引数は同じ行数の列の範囲(銘柄・利率・償還日・先渡dirty・行使後の受渡日・満期)と、ボラの範囲・取引日。
    ボラの補間の満期の軸は OptionTermTable と同じ時点で数える(今日なら今の時刻なので volatile)。"""
    return table.market_table(
        bonds, coupons, maturities, forward_dirty, forward_settle, expiries, vol_range,
        udf_common._valuation_moment(trade_date),
    )


@xw.func
@xw.arg("bases", ndim=1)
@xw.arg("forwards", ndim=1)
@xw.arg("targets", ndim=1)
@xw.arg("price_vols", ndim=1)
@xw.arg("terms", ndim=1)
def ItmBuyWriteTable(bases, forwards, targets, price_vols, terms) -> List[list]:
    """全行の [ITMバイライトのストライク, message](ItmBuyWriteStrikeの表版)。Strike basisが"ITMBW"の行だけ計算する。
    引数は同じ行数の列の範囲(Strike basis・先渡clean・スポット単価・価格ボラ・T)。"""
    return table.itm_buy_write_table(bases, forwards, targets, price_vols, terms)


@xw.func
@xw.arg("bonds", ndim=1)
@xw.arg("solves", ndim=1)
@xw.arg("fixed_strikes", ndim=1)
@xw.arg("forwards", ndim=1)
@xw.arg("call_vols", ndim=1)
@xw.arg("put_vols", ndim=1)
@xw.arg("terms", ndim=1)
@xw.arg("targets", ndim=1)
def RangeForwardTable(bonds, solves, fixed_strikes, forwards, call_vols, put_vols, terms, targets) -> List[list]:
    """RangeFwdシートの全行の [解いた脚のストライク(小数3桁で切り捨て), message]。プットを買いコールを売る組で、
    ネットの受け取り C(Kc) − P(Kp) = targets(額面100円あたりの円、空欄は0)になるように、solves(Call/Put)の脚の
    ストライクを解く。引数は同じ行数の列の範囲(銘柄・解く脚・もう片方のストライク・先渡clean・コールの価格ボラ・
    プットの価格ボラ・T・ネットの受け取り)。"""
    return table.range_forward_table(bonds, solves, fixed_strikes, forwards, call_vols, put_vols, terms, targets)


@xw.func
@xw.arg("types", ndim=1)
@xw.arg("forwards", ndim=1)
@xw.arg("strikes", ndim=1)
@xw.arg("price_vols", ndim=1)
@xw.arg("terms", ndim=1)
def PremiumTable(types, forwards, strikes, price_vols, terms) -> List[list]:
    """全行の [プレミアム(額面100円あたりの円、割引なし), message](BlackPremiumの表版)。
    引数は同じ行数の列の範囲(Call/Put・先渡clean・ストライク・価格ボラ・T)。"""
    return table.premium_table(types, forwards, strikes, price_vols, terms)


@xw.func
@xw.arg("types", ndim=1)
@xw.arg("forwards", ndim=1)
@xw.arg("strikes", ndim=1)
@xw.arg("price_vols", ndim=1)
@xw.arg("terms", ndim=1)
def GreeksTable(types, forwards, strikes, price_vols, terms) -> List[list]:
    """全行の [デルタ, ガンマ, ベガ(価格ボラ1%あたり), セータ(1営業日), message](Black式、額面100円あたりの円、
    割引なし)。引数はPremiumTableと同じ(Call/Put・先渡clean・ストライク・価格ボラ・T)。"""
    return table.greeks_table(types, forwards, strikes, price_vols, terms)


# 日付×満期日のスワップレートと行ごとの結果(DBの更新時刻ごと。朝バッチでDBが変われば作り直す)
_rates: Optional[hv.CurveRates] = None
_results: Dict[tuple, list] = {}


@xw.func
@xw.arg("bonds", ndim=1)
@xw.arg("coupons", ndim=1)
@xw.arg("maturities", ndim=1)
def VolRatioTable(bonds, coupons, maturities, trade_date, window) -> List[list]:
    """全行の [現物のHV(bp/日), スワップのHV(bp/日), 比(現物÷スワップ), 変化の数, 窓の最初の日付, 最後の日付, message]。
    引数は同じ行数の列の範囲(銘柄・利率・償還日)と、取引日・窓(営業日数、日次変化の数)。
    現物はDBの引け値、スワップは同じ償還日のOISをDBのカーブで評価したもの(engine/common/option/bond/hv.py)。"""
    global _rates
    as_of = udf_common._required_date(trade_date)
    with udf_common._historical_store() as store:
        key = udf_common._db_version(store)
        if _rates is None or _rates.db_key != key:
            _rates = hv.CurveRates(store, key)
            _results.clear()
        rows = table._rows(bonds, coupons, maturities)
        keys = [(code, coupon, maturity, as_of, window) for code, coupon, maturity in rows]
        todo = [i for i, k in enumerate(keys) if k not in _results]
        if todo:
            span = timedelta(days=hv.parse_window(window) * 2 + 20) if _valid_window(window) else timedelta(0)
            closes = _closes_by_code(store.jgb_closes_between(as_of - span, as_of))
            _rates.store = store
            computed = table.vol_ratio_table(
                [rows[i][0] for i in todo], [rows[i][1] for i in todo], [rows[i][2] for i in todo],
                closes, _rates, as_of, window,
            )
            for i, row in zip(todo, computed):
                _results[keys[i]] = row
        return [_results[k] for k in keys]


def _valid_window(window) -> bool:
    try:
        hv.parse_window(window)
        return True
    except ValueError:
        return False


def _closes_by_code(by_date) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for d, codes in by_date.items():
        for code, y in codes.items():
            out.setdefault(code.upper(), {})[d] = y
    return out


# ── 国債先物オプション(FutOptシート。engine/bond_option/futures_options.py) ─────────────────────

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
    c = futures_options.contract(d)
    return [[c.underlying], [c.expiry], [c.delivery]]


@xw.func(volatile=True)
def FutOptBusDays(expiry, trade_date) -> float:
    """
    取引最終日の15時までの残りの営業日数(今の時刻で数える。日中の残りも減るので volatile。F9のたびに数え直す)。
    T = この値 / 252(FutOptVol に渡す)。trade_date: TradeDate(今日だけ)。
    """
    _live_date(trade_date)
    d = udf_common._to_date(expiry)
    if d is None:
        raise ValueError(f"取引最終日(Expiry)が日付ではありません: {expiry!r}")
    return term.remaining_days(udf_common._now(), d)


@xw.func
@xw.arg("strikes", ndim=1)
@xw.arg("bids", ndim=1)
@xw.arg("asks", ndim=1)
def FutOptVol(option_type, futures, strikes, bids, asks, bus_days) -> List[list]:
    """
    ストライクごとの [Vol Bid, Vol Ask](Black式・割引なしの価格ボラ、%/年)。
    option_type: "Call" / "Put"。futures: 先物の値(シートでは先物のMid)。strikes・bids・asks: 縦の範囲(行をそろえる)。
    bus_days: 残りの営業日数(FutOptBusDays のセル)。T = bus_days / 252。
    気配が無い・本質的価値以下(ボラが無い)のセルは空欄。結果は引数だけで決まる(日付を受け取らない)。
    """
    days = _price(bus_days, "残りの営業日数")
    rows = futures_options.vol_rows(
        option_type, _price(futures, "先物の値"), strikes or [], bids or [], asks or [], days / term.TRADING_DAYS,
    )
    return [["" if v is None else v for v in row] for row in rows] or [[""]]


@xw.func
def FutOptRisk(coupon, maturity, forward_dirty, delivery, risk_start) -> List[list]:
    """
    CTDの [先渡複利(%), DD, MD, d²P/dy²](横にスピル。bp vol の換算に使う)。
    利回りは先物の受渡日(delivery)起点の先渡dirty(先物 × CF + 受渡日の経過利子)から、DD・MD・CXはその利回りのまま
    risk_start(取引最終日の翌営業日)起点。先物を「持った日のCTDの現物」とみなす取り決め(docs/decisions.md)。
    結果は引数だけで決まる(日付を受け取らない)。
    """
    d = pricer.futures_option_duration(
        _jgb(coupon, maturity), _number(forward_dirty, "先渡dirty"), _date(delivery, "先物の受渡日"),
        _date(risk_start, "リスクの起点"),
    )
    return [list(d)]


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


_ctd_cache: Dict[tuple, futures_options.Ctd] = {}


@xw.func
def FutOptCtd(underlying, repo, trade_date) -> List[list]:
    """
    原資産の先物のCTD。縦に [Base date(取引日より前で直近の清算値の日), Settle(その日の清算値), CTD(銘柄コード),
    Coupon(%), Maturity, CF]。基準日の受渡適格銘柄のうちネットベーシス最小(PositionSheetと同じ定義)。
    日中は固定(前日の引けで決める)。underlying: 原資産の先物のRIC(FutOptContract の Underlying)。repo: レポ(%)。
    """
    d = udf_common._required_date(trade_date, "取引日(TradeDate)")
    if udf_common._is_blank(underlying):
        raise ValueError("原資産の先物(Underlying)が空です")
    rate = _number(repo, "Repo")
    with udf_common._historical_store() as store:
        key = (str(underlying).strip().upper(), d, rate, udf_common._db_version(store))
        if key not in _ctd_cache:
            _ctd_cache[key] = futures_options.ctd(store, underlying, d, rate)
    c = _ctd_cache[key]
    return [[c.base_date], [c.settle], [c.code], [c.coupon], [c.maturity], [c.conversion_factor]]
