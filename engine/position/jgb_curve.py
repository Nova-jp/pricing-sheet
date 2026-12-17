"""
現物(JGB)の引けのカーブ(CurveMapシート。全銘柄の残存年数と複利、2026-12-17、ユーザーと決定)。

■ 目的
  基準日の引けの全銘柄を「残存年数 × 複利」の点で描き、保有銘柄(現物 + 現物オプションのデルタ)に矢印を載せる。
  このモジュールは点の表を作るだけ。矢印の長さ・向き・銘柄ごとのデルタの合計はシートの数式。

■ 値の決め方(現物のリスク bonds.py と同じ)
  - 単利: DBの基準日以前で直近の引け(jgb_closes)。全銘柄で同じ日(DBの基準日以前の最新の引けの日)のものだけを使い、
    その日に引け値が無い銘柄は出さない(古い引けを混ぜない)。
  - 単価: 単利からスポット受渡(T+1)の単価。複利: その利含み単価に合う半年複利(%、切り捨てない)。
  - 残存年数: 受渡日から償還日まで、うるう日を除く日数/365(bond.years_to_maturity)。
  - 年限: 銘柄の種別(発行時の年限。JN=2Y・JS=5Y・JB=10Y・JL=20Y・JX=30Y・JU=40Y)。グラフの色分けに使う。
  - カレント: 年限ごとに回号が一番大きい銘柄(上の条件で残った銘柄の中で)。グラフの補助線(6銘柄を直線で結ぶ)に使う。
  受渡日までに償還する銘柄は出さない。並びは償還日・銘柄コードの順(store.jgb_master)。
"""

from datetime import date
from typing import List

from engine.common import bond
from engine.common.jgb_source import KINDS
from engine.position.bonds import SPOT_SETTLEMENT_DAYS

HEADER = ["Code", "Kind", "Maturity", "Years", "Simple", "Compound", "Close date", "Current"]

# 銘柄コードの頭2文字 → 年限("JB" → "10Y")
KIND_BY_PREFIX = {prefix: tenor for tenor, prefix in KINDS.values()}


def curve_rows(store, base_date: date) -> List[list]:
    """基準日の引けの全銘柄の [Code, Kind, Maturity, Years, Simple, Compound, Close date, Current](見出しなし)。
    Close date は全行で同じ(使った引けの日)。Current は年限ごとのカレント(回号が一番大きい銘柄)なら TRUE。"""
    close_date = store.jgb_closes_last_date(base_date)
    if close_date is None:
        raise ValueError(f"{base_date}以前のJGBの引け値がDBにありません")
    settle = bond.settlement_date(base_date, SPOT_SETTLEMENT_DAYS)
    rows = []
    for m in store.jgb_master(base_date):
        if m.close_date != close_date or m.maturity <= settle:
            continue
        kind = KIND_BY_PREFIX.get(m.code[:2])
        if kind is None:
            continue
        jgb = bond.Jgb(m.coupon, m.maturity)
        clean = bond.price_from_simple_yield(jgb, m.close_yield, settle)
        dirty = clean + bond.accrued_interest(jgb, settle)
        rows.append([m.code, kind, m.maturity, bond.years_to_maturity(jgb, settle), m.close_yield,
                     bond.compound_yield(jgb, dirty, settle, truncate=False), close_date])
    if not rows:
        raise ValueError(f"{close_date}の引け値のある銘柄がありません")
    latest = {}
    for r in rows:
        latest[r[1]] = max(latest.get(r[1], 0), _issue_number(r[0]))
    return [r + [_issue_number(r[0]) == latest[r[1]]] for r in rows]


def _issue_number(code: str) -> int:
    """銘柄コードの回号("JB380" → 380)。"""
    return int(code[2:])
