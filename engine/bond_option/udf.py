"""
現物オプション・プライサー(BondOption.xlsm)のUDF。

Excelの式では書きにくいものだけをUDFにし、それ以外(受渡日・営業日数・単利⇔単価・経過利子・先渡価格・
ストライク・ボラの選択・価格ボラ・銭への換算)はExcelの式で計算する。不具合のときもセルに値を
手で入れれば残りが計算されるように、UDFは銘柄コードではなく利率・償還日のセルの値を受け取る。

  (ValuationDate・DbStamp・DataStatus は全ブック共通の engine/common/status_udf.py。BondOption.py が再エクスポートする)
  JgbMaster        : 全銘柄の [銘柄コード, 利率, 償還日, 引け値の単利, 引けの日付, RIC, ISIN, 発行日](Bondsシート。
                     DBに無い新発債は data/new_issues.toml から足す。engine/common/new_issues.py)
  JapanHolidays    : 日本の祝日(土日を除く)の一覧(Holidaysシート。engine/common/calendar_udf.py、BondOption.py が再エクスポート)
  JgbForwardRisk   : [先渡複利, 先渡DD, 先渡MD, 先渡のd²P/dy²](F7・F8。利回りの解の探索とQuantLibの
                     デュレーション・コンベクシティ。単独の確認用)
  SwaptionVol      : スワップションのノーマルvol(bp/年)を満期×テナーで補間
  BlackPremium     : プレミアム(額面100円あたりの円、割引なし)(F10)
  ItmBuyWriteStrike: ITMバイライトのストライク(ストライク+プレミアム=購入単価、F11)
  OptionTermTable  : 全行の期間T(満期までの営業日数/252。engine/common/option/term.py)
  OptionMarketTable / ItmBuyWriteTable / PremiumTable:
                     上の3つ(先渡複利・先渡MD・スポットのDDとd²P/dy²+ボラの補間、ITMBW、プレミアム)の表版。シートはこちらを使い、全行を
                     1回で計算する(1セルごとの往復を減らすため。本体は table.py)。1行用は単独の確認用に残す
  RangeForwardTable: RangeFwdシートの全行の、解く脚(Call/Put)のストライク(ネットの受け取り=指定の値、既定0)
  GreeksTable      : 全行のBlack式のデルタ・ガンマ・ベガ・セータ(額面100円あたりの円。金利1bp・ノーマルvol 1bp・
                     銭への換算はシートの式)
  VolRatioTable    : 全行の現物とスワップのヒストリカル・ボラとその比(Vol ratio。本体は hv.py)
式の詳細とシートの構成は docs/bond_option.md。

■ データ
  銘柄情報・引け値は朝のバッチ(python -m engine.common.morning_batch)がLSEGから data/historical.db に
  保存したものを読むだけ。ボラはフィード(live_feed.toml の "vol")を LiveQuotes("vol") で読んだ範囲を渡す。
  計算方法は「手動」+F9。評価日はControlシートのTradeDate(空欄・未来日はエラー)。TODAY()は使わない。
"""

from datetime import timedelta
from typing import Dict, List, Optional

import xlwings as xw

from engine.bond_option import table
from engine.bond_option.table import as_date as _date, as_number as _number
from engine.common import bond, new_issues, udf_common
from engine.common.option.bond import hv, pricer, vol
from engine.common.option.term import parse_mode


def _jgb(coupon, maturity) -> bond.Jgb:
    return bond.Jgb(_number(coupon, "利率"), _date(maturity, "償還日"))


def _blank_if_none(value):
    return "" if value is None else value


def jgb_master_rows(rows, issues: new_issues.NewIssues, as_of) -> List[list]:
    """JgbMaster の本体。rows: store.jgb_master(as_of)、issues: new_issues.load()。DBに無い新発債を足し、
    引け値はDBとファイルの新しいほう(同じ日ならDB。new_issues.close と同じ)、発行日(ファイルに書いたもの)を
    8列目に付けて償還日・銘柄コードの順に並べる。評価日までに償還した新発債は出さない。"""
    def close_cols(code, db_yield, db_date):
        manual = new_issues.file_close(issues, code, as_of)
        if manual is not None and (db_date is None or manual.as_of_date > db_date):
            return [manual.simple_yield, manual.as_of_date]
        return [_blank_if_none(db_yield), _blank_if_none(db_date)]

    def issue_col(code):
        m = issues.bonds.get(code)
        return "" if m is None or m.issue_date is None else m.issue_date

    out = []
    for r in rows:
        code = r.code.upper()
        out.append([r.code, r.coupon, r.maturity, *close_cols(code, r.close_yield, r.close_date), r.ric, r.isin,
                    issue_col(code)])
    in_db = {r.code.upper() for r in rows}
    for code, m in issues.bonds.items():
        if code not in in_db and m.maturity > as_of:
            out.append([code, m.coupon, m.maturity, *close_cols(code, None, None), "", "", issue_col(code)])
    return sorted(out, key=lambda row: (row[2], row[0]))


@xw.func
def JgbMaster(valuation_date=None) -> List[list]:
    """全銘柄(償還日の順)の [銘柄コード, 利率(%), 償還日, 引け値の単利(%), 引けの日付, RIC, ISIN, 発行日]。
    引け値は評価日以前で直近のもの。無ければ空欄。DBに無い新発債と、その引け値(WIの引け等)は data/new_issues.toml
    から足す(RIC・ISINは空欄)。発行日はファイルに書いた銘柄だけ(engine/common/new_issues.py)。
    評価日の空欄・未来日はエラー。"""
    as_of = udf_common._required_date(valuation_date)
    with udf_common._historical_store() as store:
        rows = store.jgb_master(as_of)
    if not rows:
        raise ValueError("JGBの銘柄がDBにありません(python -m engine.common.morning_batch でLSEGから取得してください)")
    return jgb_master_rows(rows, new_issues.load(), as_of)


@xw.func
def JgbForwardRisk(coupon, maturity, forward_dirty, forward_settle) -> List[list]:
    """[先渡複利(%), 先渡DD, 先渡MD, 先渡のd²P/dy²(利回り1%の2乗あたり)](横にスピル)。
    forward_dirty は先渡dirty、forward_settle は行使後の受渡日。単独の確認用。"""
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
def OptionTermTable(bonds, expiries, time_decay, trade_date) -> List[list]:
    """全行の期間T(年、満期までの残りの営業日数/252)の縦1列。引数は同じ行数の列の範囲(銘柄・満期)と、
    残存期間の数え方(TimeDecay。Continuous = 満期日の15時まで、取引日が今日なら今の時刻で数える / Daily = 今日の翌営業日から
    満期日までの営業日数。満期日の当日は0 = 本源的価値)と取引日。日中の残りが減っていくので volatile(F9のたびに数え直す)。
    銘柄が空欄の行は空欄。計算できない行は理由の文字列。"""
    return table.term_table(bonds, expiries, udf_common._valuation_moment(trade_date), parse_mode(time_decay))


@xw.func(volatile=True)
@xw.arg("bonds", ndim=1)
@xw.arg("coupons", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("spot_dirty", ndim=1)
@xw.arg("spot_settle", ndim=1)
@xw.arg("forward_dirty", ndim=1)
@xw.arg("forward_settle", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("vol_range", ndim=2)
def OptionMarketTable(
    bonds, coupons, maturities, spot_dirty, spot_settle, forward_dirty, forward_settle, expiries, vol_range,
    time_decay, trade_date,
) -> List[list]:
    """全行の [先渡複利(%), スポットDD, 先渡MD, スポットのd²P/dy², ノーマルvol(bp/年、補間), message]。
    スポットのDD・d²P/dy²はデルタ・ガンマをスポットの利回り1bpに換えるのに、先渡MDは価格ボラに使う。
    引数は同じ行数の列の範囲(銘柄・利率・償還日・スポットdirty・スポット受渡日・先渡dirty・行使後の受渡日・満期)と、ボラの範囲・取引日。
    ボラの補間の満期の軸は OptionTermTable と同じ時点・同じ数え方(time_decay)で数える(今日なら今の時刻なので volatile)。
    vol_range は同じ数え方で割ったvol(SwaptionVolRows)にする。"""
    return table.market_table(
        bonds, coupons, maturities, spot_dirty, spot_settle, forward_dirty, forward_settle, expiries, vol_range,
        udf_common._valuation_moment(trade_date), parse_mode(time_decay),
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
