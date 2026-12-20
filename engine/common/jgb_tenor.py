"""
国債の種類ごとの代表年限の利回り(新発の枠を外した既発2枠の内挿)。朝バッチが jgb_closes から日次で計算して
jgb_tenor_yields に保存し、PositionSheetのスワップ+国債のPCA(history の dataset "swap_jgb")が読む。
決まりの理由・調べたことは research/docs/jgb_curve.md(研究で決めた作り方をそのまま本体に移したもの)。

■ 決まり
  1. 種類ごとに、その日のカレント(その日までにDBに引け値が出た銘柄のうち、償還日がいちばん長いもの)と同じ償還日の
     銘柄(新発の枠)を全部外す。利率を変えるための新しい回号は前の回号と同じ償還日になるので、回号ではなく償還日の
     枠で数える。
  2. 手前の枠を、代表年限 T をはさむところまでさかのぼる(最大 MAX_SLOTS 枠)。
  3. はさむ隣どうしの2枠を残存年数で按分する(複利利回りの直線補間)。外挿はしない(はさめない日は作らない)。
  枠の値は、その枠の銘柄のうちその日に値のあるものの複利利回りの平均。残存は受渡日(T+1)起点の ACT/365。
  2本は残存年数だけで決まるので、新発が出ても替わらない(機械的な跳ねが入らない)。

■ 研究(Neon)との違い
  - 新発として扱い始める日は、初回入札日ではなく「DBに初めて引け値が出た日」。入札日と数日ずれても、はさむ2枠は
    代表年限のすぐ上下の枠なので替わらない(新発を外すかで変わるのはいちばん長い枠だけ)。
  - 複利は、DBの引け値の単利(みずほ→大和→JCL)から asw.spot_bond で計算し直した半年複利(T+1受渡の単価を小数3桁で
    切り捨て → 利含み単価に一致する複利、小数3桁で切り捨て。ASWと同じ)。研究はJSDAの平均値の複利。
  - 種類は銘柄コードの記号(JN=2Y・JS=5Y・JB=10Y・JL=20Y・JX=30Y・JU=40Y、jgb_source.KINDS)から決める。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import QuantLib as ql

from engine.common import asw, bond, jgb_source
from engine.common.conventions import CALENDAR

# 種類 → 代表年限(年)。全日はさめて、月で割り切れる(OISのパーも同じ年限で出せる)年限(research/docs/jgb_curve.md)
REPRESENTATIVE: Dict[str, float] = {"2Y": 1.75, "5Y": 4.25, "10Y": 9.25, "20Y": 19.25, "30Y": 29.25, "40Y": 37.5}
MAX_SLOTS = 4  # さかのぼる枠の最大(2年は4枠要る。他は3枠で足りる)
# PCAの銘柄名(history の dataset "swap_jgb")の頭。JGB2Y・JGB10Y 等
LABEL_PREFIX = "JGB"
# 計算方法の名前(作り方を変えたら変える。全日付を計算し直す)
METHOD = "prior-two-slots/first-close-as-new/compound-from-close-simple/v1"

_KIND_OF_PREFIX: Dict[str, str] = {prefix: tenor for tenor, prefix in jgb_source.KINDS.values()}


@dataclass(frozen=True)
class Bond:
    code: str
    kind: str
    coupon: float
    maturity: date
    first_seen: date  # DBに初めて引け値が出た日。この日から新発として扱う


@dataclass(frozen=True)
class TenorYield:
    kind: str
    tenor: float
    value: float  # 複利利回り(%)
    short: date  # はさむ2枠の短い方の償還日
    long: date  # 長い方の償還日
    weight_long: float  # 長い方の重み(0〜1)


def label(kind: str) -> str:
    """種類 → PCAの銘柄名(2Y → JGB2Y)。"""
    return f"{LABEL_PREFIX}{kind}"


def kind_of(code: str) -> Optional[str]:
    """銘柄コード → 種類(JB380 → 10Y)。JGB(固定利付)の記号でなければ None。"""
    return _KIND_OF_PREFIX.get(str(code)[:2].upper())


def _years(settle: date, maturity: date) -> float:
    return (maturity - settle).days / 365.0


def prior_slots(bonds: Sequence[Bond], trade_date: date) -> List[date]:
    """新発の枠を除いた償還日の枠(新しい順=長い順)。bonds は1つの種類の銘柄。"""
    live = [b for b in bonds if b.first_seen <= trade_date and b.maturity > trade_date]
    if not live:
        return []
    newest = max(b.maturity for b in live)
    return sorted({b.maturity for b in live if b.maturity < newest}, reverse=True)


def bracket(bonds: Sequence[Bond], trade_date: date, tenor: float,
            max_slots: int = MAX_SLOTS) -> Optional[Tuple[date, date, float]]:
    """代表年限 tenor をはさむ隣どうしの2枠 (短い方の償還日, 長い方の償還日, 長い方の重み)。はさめなければ None。"""
    settle = bond.settlement_date(trade_date, 1)
    slots = prior_slots(bonds, trade_date)[:max_slots]
    for longer, shorter in zip(slots, slots[1:]):
        t_long, t_short = _years(settle, longer), _years(settle, shorter)
        if t_short <= tenor <= t_long:
            return shorter, longer, (tenor - t_short) / (t_long - t_short)
    return None


def _slot_yield(bonds: Sequence[Bond], maturity: date, yield_of: Callable[[Bond], Optional[float]]) -> Optional[float]:
    values = [y for y in (yield_of(b) for b in bonds if b.maturity == maturity) if y is not None]
    return sum(values) / len(values) if values else None


def tenor_yield(trade_date: date, bonds: Sequence[Bond], yield_of: Callable[[Bond], Optional[float]], tenor: float,
                max_slots: int = MAX_SLOTS) -> Optional[TenorYield]:
    """1日・1種類の代表年限の利回り。yield_of は銘柄 → その日の複利(%、無ければ None)。
    はさめない・はさむ枠に値が無いときは None。"""
    found = bracket(bonds, trade_date, tenor, max_slots)
    if found is None:
        return None
    shorter, longer, w = found
    y_long, y_short = _slot_yield(bonds, longer, yield_of), _slot_yield(bonds, shorter, yield_of)
    if y_long is None or y_short is None:
        return None
    return TenorYield(bonds[0].kind, tenor, y_short + w * (y_long - y_short), shorter, longer, w)


# ---------------------------------------------------------------- DB(朝バッチ)

def bonds_by_kind(master: Iterable, closes: Mapping[date, Mapping[str, float]]) -> Dict[str, List[Bond]]:
    """jgb_bonds の行(code・coupon・maturity)と引け値 → {種類: [Bond]}。引け値が1件も無い銘柄は除く。"""
    first: Dict[str, date] = {}
    for d in sorted(closes):
        for code in closes[d]:
            first.setdefault(code, d)
    out: Dict[str, List[Bond]] = {k: [] for k in REPRESENTATIVE}
    for r in master:
        kind = kind_of(r.code)
        if kind in out and r.code in first:
            out[kind].append(Bond(r.code, kind, r.coupon, r.maturity, first[r.code]))
    return out


def day_inputs(trade_date: date, bonds: Mapping[str, Sequence[Bond]], simple: Mapping[str, float]) -> list:
    """その日の計算の入力(種類ごとに、はさむ2枠と、その枠の銘柄の引け値の単利・利率・償還日)。ハッシュ用。"""
    rows = []
    for kind, tenor in REPRESENTATIVE.items():
        found = bracket(bonds.get(kind, ()), trade_date, tenor)
        if found is None:
            rows.append([kind, None])
            continue
        shorter, longer, _ = found
        used = sorted(
            (b.code, simple.get(b.code), b.coupon, b.maturity.isoformat())
            for b in bonds[kind] if b.maturity in (shorter, longer)
        )
        rows.append([kind, shorter.isoformat(), longer.isoformat(), used])
    return rows


def input_hash(rows: list) -> str:
    payload = json.dumps({"method": METHOD, "tenors": REPRESENTATIVE, "inputs": rows}, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def compute_day(trade_date: date, bonds: Mapping[str, Sequence[Bond]], simple: Mapping[str, float]) -> List[TenorYield]:
    """その日の種類ごとの代表年限の複利。はさめない種類は入れない。"""
    cache: Dict[str, Optional[float]] = {}

    def yield_of(b: Bond) -> Optional[float]:
        if b.code not in cache:
            y = simple.get(b.code)
            cache[b.code] = None if y is None else asw.spot_bond(
                bond.Jgb(b.coupon, b.maturity), y, trade_date).compound_yield
        return cache[b.code]

    out = []
    for kind, tenor in REPRESENTATIVE.items():
        r = tenor_yield(trade_date, bonds.get(kind, ()), yield_of, tenor)
        if r is not None:
            out.append(r)
    return out


def build(store, rebuild: bool = False, log=print) -> Dict[date, str]:
    """store(historical_store.HistoricalStore)の引け値のある全営業日について jgb_tenor_yields を作る。
    入力が変わった日だけ計算する。計算しなかった日(引け値の無くなった日)の行は消す。失敗した日 → 内容 を返す。"""
    closes = store.jgb_closes_all()
    if not closes:
        log("国債の代表年限: 引け値が無いためスキップ")
        return {}
    bonds = bonds_by_kind(store.jgb_master(date.max), closes)
    existing = {} if rebuild else store.jgb_tenor_input_hashes()
    keep: List[date] = []
    built = 0
    failed: Dict[date, str] = {}
    missing: Dict[str, int] = {k: 0 for k in REPRESENTATIVE}
    with store:
        for d in sorted(closes):
            if not CALENDAR.isBusinessDay(ql.Date.from_date(d)):
                continue
            rows = day_inputs(d, bonds, closes[d])
            h = input_hash(rows)
            if existing.get(d) == h:
                keep.append(d)
                continue
            try:
                result = compute_day(d, bonds, closes[d])
            except Exception as e:  # 1日の失敗で全体を止めない
                failed[d] = str(e)
                continue
            for kind in set(REPRESENTATIVE) - {r.kind for r in result}:
                missing[kind] += 1
            store.save_jgb_tenor_day(d, result, h)
            keep.append(d)
            built += 1
        removed = store.delete_jgb_tenor_except(keep)
    log(f"国債の代表年限: 新規/更新 {built}日 / 変更なし {len(keep) - built}日 / 失敗 {len(failed)}日 / "
        f"古い行を削除 {removed}日")
    gaps = ", ".join(f"{k} {n}日" for k, n in missing.items() if n)
    if gaps:
        log(f"  はさめない・値の無い日(今回計算した日のうち): {gaps}")
    for d, msg in sorted(failed.items()):
        log(f"  {d}: 国債の代表年限の失敗 {msg}")
    return failed
