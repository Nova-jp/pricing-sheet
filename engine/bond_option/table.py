"""
BondOption.xlsmのOptionシートの全行を1回でまとめて計算する(表UDFの本体)。

xlwingsのUDFは1セルごとにExcelとの往復がかかり、行ごとにUDFを置くと再計算の時間がセルの数で決まる
(PricingTableと同じ理由、docs/decisions.mdの「Excelとの分担」)。QuantLibが必要な計算だけを列ごとの範囲で受け取り、
行ごとの結果を1つの配列で返す。四則演算程度の計算(単利⇔単価・先渡価格・ボラの換算・ストライク)は
Excelの式のまま残す。

シートでは表UDFを右の計算用の領域にスピルさせ、表示の列はそのセルを参照するだけにする。表示の
セルを手で上書きすれば、下流の式(とその先の表UDF)はその値で計算される。

  term_table        : [期間T](満期までの時間。engine/common/option/term.py。今日なら今の時刻で数える)
  market_table      : [先渡複利, スポットDD, 先渡MD, スポットのd²P/dy², ノーマルvol(補間), message](F7・F8・F12・ボラの補間。
                      スポットの2つはグリークスの換算、先渡MDは価格ボラに使う)
  itm_buy_write_table: [ストライク, message](F11。Strike basisが"ITMBW"の行だけ)
  range_forward_table: [解いた脚のストライク, message](RangeFwdシート。F14)
  premium_table     : [プレミアム(額面100円あたりの円), message](F10)
  greeks_table      : [デルタ, ガンマ, ベガ, セータ, message](F13。Black式、額面100円あたりの円。金利・ノーマルvol・
                      銭への換算はシートの式)
  vol_ratio_table   : [現物のHV, スワップのHV, 比, 変化の数, 窓の最初の日付, 最後の日付, message](hv.py)

■ エラー
  1行の入力の誤りで表全体をエラーにしない。計算できなかった列は空欄にし、理由をmessage列に出す
  (シートの表示の列は空欄を#N/Aにする)。計算しない行(銘柄が空欄等)は全部空欄。
"""

import datetime
from datetime import date
from typing import Callable, List, Sequence

from engine.common import bond, udf_common
from engine.common.option import term
from engine.common.option.bond import hv, pricer, vol

ITMBW = "ITMBW"


def as_date(value, name: str) -> date:
    """日付だけを受け付ける(スワップ用のIMMコード・テナーの表記は通さない)。"""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return udf_common._to_date(value)  # Excelのシリアル値
    if udf_common._is_blank(value):
        raise ValueError(f"{name}が空です")
    raise ValueError(f"{name}は日付です: {value!r}")


def as_number(value, name: str) -> float:
    if udf_common._is_blank(value):
        raise ValueError(f"{name}が空です")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}は数値です: {value!r}")


def _rows(*columns: Sequence) -> List[tuple]:
    """列ごとの範囲 → 行ごとの組。列の長さが違えば短い列を空欄で埋める。"""
    cols = [list(c) if isinstance(c, (list, tuple)) else [c] for c in columns]
    n = max(len(c) for c in cols)
    return list(zip(*(c + [None] * (n - len(c)) for c in cols)))


def _try(f: Callable, errors: List[str], label: str):
    try:
        return f()
    except Exception as e:
        errors.append(f"{label}: {e}")
        return ""


def term_table(bonds: Sequence, expiries: Sequence, trade_date: term.When,
               mode: str = term.CONTINUOUS_MODE) -> List[list]:
    """行ごとの [期間T(年)](term.option_term)。銘柄が空欄の行は空欄。計算できない行(満期が取引日以前等)は
    理由の文字列を返す(message列が無いため。下流の表UDFのmessageにそのまま出る)。"""
    out = []
    for code, expiry in _rows(bonds, expiries):
        if udf_common._is_blank(code):
            out.append([""])
            continue
        try:
            out.append([term.option_term(trade_date, as_date(expiry, "満期"), mode=mode)])
        except Exception as e:
            out.append([f"Term: {e}"])
    return out


def market_table(
    bonds: Sequence, coupons: Sequence, maturities: Sequence, spot_dirty: Sequence, spot_settle: Sequence,
    forward_dirty: Sequence, forward_settle: Sequence, expiries: Sequence, vol_rows: Sequence, trade_date: term.When,
    mode: str = term.CONTINUOUS_MODE,
) -> List[list]:
    """行ごとの [先渡複利(%), スポットDD, 先渡MD, スポットのd²P/dy², ノーマルvol(bp/年、補間), message]。
    銘柄が空欄の行は空欄。"""
    grid_errors: List[str] = []
    grid = _try(lambda: vol.build_grid([list(r) for r in (vol_rows or []) if r is not None], trade_date, mode),
                grid_errors, "Vol")
    out = []
    for code, coupon, maturity, s_dirty, s_settle, dirty, settle, expiry in _rows(
            bonds, coupons, maturities, spot_dirty, spot_settle, forward_dirty, forward_settle, expiries):
        if udf_common._is_blank(code):
            out.append([""] * 6)
            continue
        errors: List[str] = []
        jgb = _try(lambda: bond.Jgb(as_number(coupon, "利率"), as_date(maturity, "償還日")), errors, "Bond")
        fwd = spot = ""
        if jgb != "":
            fwd = _try(lambda: pricer.forward_duration(
                jgb, as_number(dirty, "先渡dirty"), as_date(settle, "行使後の受渡日"),
            ), errors, "Fwd risk")
            spot = _try(lambda: pricer.spot_duration(
                jgb, as_number(s_dirty, "スポットdirty"), as_date(s_settle, "スポット受渡日"),
            ), errors, "Spot risk")
        if grid_errors:
            normal = ""
            errors.extend(grid_errors)
        else:
            normal = _try(lambda: vol.grid_vol(grid, trade_date, as_date(expiry, "満期"), as_date(maturity, "償還日"),
                                               mode),
                          errors, "Vol")
        out.append([fwd.compound_yield if fwd != "" else "", spot.dollar_duration if spot != "" else "",
                    fwd.modified_duration if fwd != "" else "", spot.dollar_convexity if spot != "" else "",
                    normal, " / ".join(errors)])
    return out


def itm_buy_write_table(
    bases: Sequence, forwards: Sequence, targets: Sequence, price_vols: Sequence, terms: Sequence,
) -> List[list]:
    """行ごとの [ストライク, message]。Strike basisが"ITMBW"の行だけ計算する(それ以外は空欄)。"""
    out = []
    for basis, forward, target, price_vol, term in _rows(bases, forwards, targets, price_vols, terms):
        if str(basis or "").strip().upper() != ITMBW:
            out.append(["", ""])
            continue
        errors: List[str] = []
        k = _try(lambda: pricer.itm_buy_write_strike(
            as_number(forward, "先渡価格"), as_number(target, "購入単価"), as_number(price_vol, "価格ボラ"),
            as_number(term, "期間"),
        ), errors, "ITMBW")
        out.append([k, " / ".join(errors)])
    return out


def range_forward_table(
    bonds: Sequence, solves: Sequence, fixed_strikes: Sequence, forwards: Sequence, call_vols: Sequence,
    put_vols: Sequence, terms: Sequence, targets: Sequence,
) -> List[list]:
    """RangeFwdシートの行ごとの [解いた脚のストライク, message](pricer.range_forward_strike)。
    solves: 解く脚(Call/Put)、fixed_strikes: もう片方の脚のストライク、targets: ネットの受け取り
    (額面100円あたりの円、空欄は0 = ゼロコスト)。銘柄が空欄の行は空欄。"""
    out = []
    for code, solve, fixed, forward, call_vol, put_vol, term, target in _rows(
            bonds, solves, fixed_strikes, forwards, call_vols, put_vols, terms, targets):
        if udf_common._is_blank(code):
            out.append(["", ""])
            continue
        errors: List[str] = []
        k = _try(lambda: pricer.range_forward_strike(
            "" if udf_common._is_blank(solve) else solve, as_number(fixed, "固定する脚のストライク"),
            as_number(forward, "先渡価格"), as_number(call_vol, "コールの価格ボラ"),
            as_number(put_vol, "プットの価格ボラ"), as_number(term, "期間"),
            0.0 if udf_common._is_blank(target) else as_number(target, "ネットの受け取り"),
        ), errors, "Range fwd")
        out.append([k, " / ".join(errors)])
    return out


def premium_table(
    types: Sequence, forwards: Sequence, strikes: Sequence, price_vols: Sequence, terms: Sequence,
) -> List[list]:
    """行ごとの [プレミアム(額面100円あたりの円、割引なし), message]。種類(Call/Put)が空欄の行は空欄。"""
    out = []
    for option_type, forward, strike, price_vol, term in _rows(types, forwards, strikes, price_vols, terms):
        if udf_common._is_blank(option_type):
            out.append(["", ""])
            continue
        errors: List[str] = []
        premium = _try(lambda: pricer.black_premium(
            option_type, as_number(forward, "先渡価格"), as_number(strike, "ストライク"),
            as_number(price_vol, "価格ボラ"), as_number(term, "期間"),
        ), errors, "Premium")
        out.append([premium, " / ".join(errors)])
    return out


def greeks_table(
    types: Sequence, forwards: Sequence, strikes: Sequence, price_vols: Sequence, terms: Sequence,
) -> List[list]:
    """行ごとの [デルタ(∂プレミアム/∂先渡clean), ガンマ(∂²/∂先渡clean²), ベガ(価格ボラ1%あたりの円),
    セータ(1営業日の円), message](額面100円あたり、割引なし。pricer.black_greeks)。引数は premium_table と同じ。
    種類(Call/Put)が空欄の行は空欄。"""
    out = []
    for option_type, forward, strike, price_vol, term in _rows(types, forwards, strikes, price_vols, terms):
        if udf_common._is_blank(option_type):
            out.append([""] * 5)
            continue
        errors: List[str] = []
        g = _try(lambda: pricer.black_greeks(
            option_type, as_number(forward, "先渡価格"), as_number(strike, "ストライク"),
            as_number(price_vol, "価格ボラ"), as_number(term, "期間"),
        ), errors, "Greeks")
        row = [g.delta, g.gamma, g.vega, g.theta] if g != "" else [""] * 4
        out.append(row + [" / ".join(errors)])
    return out


def vol_ratio_table(
    bonds: Sequence, coupons: Sequence, maturities: Sequence, closes_by_code, rates: "hv.CurveRates",
    trade_date: date, window,
) -> List[list]:
    """行ごとの [現物のHV(bp/日), スワップのHV(bp/日), 比, 変化の数, 窓の最初の日付, 最後の日付, message]。
    closes_by_code: {銘柄コード: {日付: 引け値の単利}}。銘柄が空欄の行は空欄。"""
    blank = [""] * 7
    try:
        n = hv.parse_window(window)
    except ValueError as e:
        return [blank if udf_common._is_blank(code) else [""] * 6 + [f"HV: {e}"] for code in _column(bonds)]
    parsed = []
    for code, coupon, maturity in _rows(bonds, coupons, maturities):
        if udf_common._is_blank(code):
            parsed.append(None)
            continue
        errors: List[str] = []
        jgb = _try(lambda: bond.Jgb(as_number(coupon, "利率"), as_date(maturity, "償還日")), errors, "HV")
        parsed.append((str(code).strip().upper(), jgb, errors))
    rates.fill(hv.needed(rates.curve_dates, closes_by_code,
                         [(c, j) for c, j, e in filter(None, parsed) if not e], trade_date, n))
    out = []
    for item in parsed:
        if item is None:
            out.append(blank)
            continue
        code, jgb, errors = item
        got = "" if errors else _try(
            lambda: hv.vol_ratio_or_one(jgb, closes_by_code.get(code, {}), rates, trade_date, n), errors, "HV")
        if got == "":
            row = [""] * 6
        else:
            r, ratio, note = got
            row = [r.bond_hv, r.swap_hv, ratio, r.changes, r.first, r.last] if r is not None else ["", "", ratio, 0, "", ""]
            if note:
                errors.append(f"HV: {note}")
        out.append(row + [" / ".join(errors)])
    return out


def _column(values) -> list:
    return list(values) if isinstance(values, (list, tuple)) else [values]
