"""
Positionシートの下段の、マーケットの今の値を見る枠(ASW・Fwd)の計算。PCAの枠は分析ブックと同じUDF
(engine/common/pca_udf.py)を使う。docs/position.md の「マーケットの枠」。

■ ASW(カレントの6本)
  定義は分析ブック・朝バッチと同じ(engine/common/asw.py): ASW = 現物の複利 − MMS(bp)。
  - 現物: フィード("jgb")のカレントの単利のミッド(シートで上書き可)→ スポット受渡(T+1)の単価 → 半年複利。
    利率・償還日はフィードの値(新発で朝バッチの銘柄情報にまだ無くても計算できる)。
  - MMS: 評価日のカーブ(今日ならライブ)の、スポット(T+2)起算・償還日満期のOIS(Act/365、PA/SAはシートで選ぶ)。
  - 引け: DBの asw_quotes(朝バッチが基準日の引け値とカーブで計算した値)。

■ Fwd(NyMy)
  分析ブックのFwdMonitorの FwdLive と同じ取引(取引日のスポット日+N年から M年の標準のOIS)。引けは同じ取引を
  基準日のカーブで評価する(1日分のロールダウンを含めない。FwdMonitorの dF と同じ考え方)。
"""

from datetime import date
from typing import List, Optional, Sequence

from engine.common import asw, bond
from engine.common.forward import label_name, live_terms  # noqa: F401(udfが使う)
from engine.common.jgb_source import KINDS
from engine.common.market_data import Market
from engine.common.swap_pricer import par_rate

ASW_HEADER = ("Compound (%)", "MMS (%)", "ASW (bp)", "Message")
_KIND_DIGITS = {letters: digits for digits, (_, letters) in KINDS.items()}


def bond_code(name: str) -> str:
    """フィードの銘柄コード(JB380)→ asw_quotes の bond_code(003800067)。"""
    s = str(name).strip().upper()
    kind, number = s[:2], s[2:]
    if kind not in _KIND_DIGITS or not number.isdigit():
        raise ValueError(f"銘柄コードの形ではありません(例 JB380): {name!r}")
    return f"{int(number):05d}00{_KIND_DIGITS[kind]}"


def asw_row(market: Market, coupon: float, maturity: date, simple_yield: float, convention: str) -> list:
    """[複利(%), MMS(%), ASW(bp)]。"""
    spot = asw.spot_bond(bond.Jgb(coupon, maturity), simple_yield, market.valuation_date)
    mms = asw.mms_rate(market, maturity, asw.MMS_CONVENTIONS[convention])
    return [spot.compound_yield, mms, (spot.compound_yield - mms) * 100.0]


def asw_rows(market_of, rows: Sequence[Sequence], convention: str) -> List[list]:
    """rows: 行ごとの [銘柄コード, 償還日, 利率(%), 単利(%)](銘柄コードが空欄の行は空欄)。
    market_of: 評価日のMarketを返す関数(空欄だけの表ではカーブを組まない)。計算できない行は値を空欄にして
    Messageに理由を出す(他の行は続ける)。"""
    out: List[list] = []
    market: Optional[Market] = None
    for code, maturity, coupon, simple in rows:
        if code is None or str(code).strip() == "":
            out.append(["", "", "", ""])
            continue
        try:
            if maturity is None or coupon is None or simple is None:
                raise ValueError("償還日・利率・単利のどれかが空欄です")
            if market is None:
                market = market_of()
            out.append(asw_row(market, float(coupon), maturity, float(simple), convention) + [""])
        except Exception as exc:  # noqa: BLE001 行ごとの理由をMessageに出す
            out.append(["", "", "", f"{code}: {exc}"])
    return out


def forward_rates(market: Market, labels: Sequence[str], terms_date: date) -> List[float]:
    """terms_date の取引(スポット日+N年から M年)を market のカーブで評価したFwdスワップレート(%)。"""
    return [par_rate(market, t).target_fixrate for t in live_terms(labels, terms_date)]
