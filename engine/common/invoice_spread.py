"""
長期国債先物のインボイススプレッド(ユーザー決定 2026-11-29)。ASWPricerシートの上の欄(リアルタイム)と、
朝バッチの日次の値(DBの fut_invoice。SwapAnalysisのFutBasisシートが読む)の両方がここを使う。

■ 定義(ASW = 現物の複利 − MMS を、先物の受渡日に移したもの)
  インボイススプレッド = 先物インプライド複利 − フォワードMMS
  - 先物インプライド複利: CTDを受渡日 D に受渡価格 F × CF(単価)で受け渡すときの利含み単価
    (F × CF + 経過利子(D))に一致する半年複利(うるう日除き/365、D起点。bond.compound_yield)。
    ASWの複利と違い小数3桁で切り捨てない(外の参照値に合わせる必要が無く、0.1bpの段がリアルタイムの動きや
    日々の変化に混ざるため)。
  - フォワードMMS: 起算日 = 受渡日 D、満期日 = CTDの償還日(Modified Following)。規約はASWのMMSと同じ
    (償還日から遡る日程BWD、固定側Act/365でPA/SA、変動側も同じ頻度。asw.MMS_CONVENTIONS)。
  - CTD = 受渡適格銘柄のうちネットベーシス最小(jgb_futures.cheapest)。インボイススプレッドそのものは
    先物価格・交換係数・カーブだけで決まり、現物の利回り・レポはCTDの選び方にだけ効く。
■ 日次の値(朝バッチ、build)
  カーブ(curves)と先物の清算値(fut_settles)がそろう全日付・全限月(取引最終日まで)について、その日の引け値・
  レポ(TONA実績の階段。FutBasisシートの既定と同じ jgb_futures.repo_steps)で選んだCTDのインボイススプレッドを
  計算し、fut_invoice に日付ごと丸ごと置き換えて保存する。レポの段が無い日(TONA実績より前)はCTDを選べないので
  計算しない。入力のハッシュが前回と同じ日は計算し直さない。
"""

import hashlib
import json
from datetime import date
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence

from engine.common import bond
from engine.common import jgb_futures as jf
from engine.common.asw import MMS_CONVENTIONS
from engine.common.jgb_futures import BasisRow, BondQuote, Contract, RepoStep
from engine.common.market_data import Market
from engine.common.swap_pricer import par_rate, swap_dates
from engine.common.terms import SwapTerms

# 計算方法の名前(定義・規約を変えたら変える。全日付を計算し直す)
INVOICE_METHOD = "ctd-netbasis-fwd-compound-minus-fwd-mms-bwd-act365/v1"


class ImpliedYield(NamedTuple):
    delivery: date
    conversion_factor: float
    invoice_price: float  # 受渡価格 F × CF(単価、額面100円あたり)
    implied_yield: float  # 先物インプライド複利(%、切り捨てない)


class Invoice(NamedTuple):
    contract: Contract
    futures_price: float
    code: str
    coupon: float
    maturity: date
    delivery: date
    conversion_factor: float
    invoice_price: float
    implied_yield: float  # %
    swap_start: date  # フォワードMMSの起算日・満期日(休日調整後)
    swap_end: date
    mms_pa: float  # %
    mms_sa: float  # %

    @property
    def spread_pa(self) -> float:
        """インボイススプレッド(%、PA)。bpへの換算はシートで行う。"""
        return self.implied_yield - self.mms_pa

    @property
    def spread_sa(self) -> float:
        return self.implied_yield - self.mms_sa


def implied_yield(contract: Contract, futures_price: float, coupon: float, maturity: date) -> ImpliedYield:
    """CTD(利率・償還日)を受渡日に F × CF で受け渡すときの複利。"""
    delivery = jf.delivery_date(contract)
    if delivery >= maturity:
        raise ValueError(f"{contract.label}限の受渡日 {delivery} が償還日 {maturity} 以降です")
    jgb = bond.Jgb(coupon, maturity)
    cf = jf.conversion_factor(coupon, maturity, contract)
    invoice = futures_price * cf
    dirty = invoice + bond.accrued_interest(jgb, delivery)
    return ImpliedYield(delivery, cf, invoice, bond.compound_yield(jgb, dirty, delivery, truncate=False))


def forward_mms_terms(delivery: date, maturity: date, freq: str) -> SwapTerms:
    return SwapTerms(delivery, MMS_CONVENTIONS[freq], end=maturity)


def invoice_spread(market: Market, contract: Contract, futures_price: float, ctd: BondQuote) -> Invoice:
    """1限月・1銘柄(ctd)のインボイススプレッド。ctd.simple_yield は使わない(CTDの選択にだけ使う値)。"""
    iy = implied_yield(contract, futures_price, ctd.coupon, ctd.maturity)
    if iy.delivery <= market.valuation_date:
        raise ValueError(f"{contract.label}限の受渡日 {iy.delivery} が評価日 {market.valuation_date} 以前です")
    pa, sa = (par_rate(market, forward_mms_terms(iy.delivery, ctd.maturity, f)).target_fixrate for f in ("PA", "SA"))
    start, end = swap_dates(forward_mms_terms(iy.delivery, ctd.maturity, "SA"))
    return Invoice(
        contract, futures_price, ctd.code, ctd.coupon, ctd.maturity, iy.delivery, iy.conversion_factor,
        iy.invoice_price, iy.implied_yield, start, end, pa, sa,
    )


def ctd_quote(row: BasisRow) -> BondQuote:
    return BondQuote(row.code, row.coupon, row.maturity, row.simple_yield)


def resolve_contract(text, as_of: date) -> Contract:
    """限月の指定 → Contract。"C1" = その日の期近(取引最終日の翌日に次の限月)、"C2" = その次。
    それ以外は Contract.parse("2026-12" / "JGBZ6")。"""
    s = str(text).strip().upper()
    if s in ("C1", "C2"):
        front = jf.front_contract(as_of)
        return front if s == "C1" else front.next()
    return Contract.parse(s)


# ── 日次の値(朝バッチ) ──────────────────────────────────────────────────────

class InvoiceDay(NamedTuple):
    """fut_invoice の1行(日付を除く)。"""

    contract: str  # "2026-12"
    futures_price: float  # その日の清算値
    repo: float  # CTDの選択に使ったレポ(%)
    code: str  # CTD
    implied_yield: float  # %
    mms_pa: float  # %
    mms_sa: float  # %


def compute_day(
    market: Market, settles: Dict[Contract, float], quotes: Sequence[BondQuote], repo: float,
) -> tuple:
    """その日の全限月(取引最終日まで)のインボイススプレッド。
    → ([InvoiceDay], {限月: 失敗の内容})。受渡適格銘柄の引け値が無い限月は計算しない(失敗にもしない)。"""
    d = market.valuation_date
    out: List[InvoiceDay] = []
    errors: Dict[str, str] = {}
    for contract in sorted(settles):
        if jf.last_trade_date(contract) < d:
            continue
        price = settles[contract]
        try:
            ctd = jf.cheapest(jf.basis_table(contract, price, d, quotes, repo))
            if ctd is None:
                continue
            inv = invoice_spread(market, contract, price, ctd_quote(ctd))
        except Exception as e:  # 1限月の失敗で日付全体を止めない
            errors[contract.label] = str(e)
            continue
        out.append(InvoiceDay(contract.label, price, repo, inv.code, inv.implied_yield, inv.mms_pa, inv.mms_sa))
    return out, errors


def input_hash(
    curve_hash: str, settles: Dict[Contract, float], quotes: Sequence[BondQuote], repo: float,
) -> str:
    payload = json.dumps({
        "method": INVOICE_METHOD, "curve": curve_hash, "repo": repo,
        "settles": sorted((c.label, p) for c, p in settles.items()),
        "quotes": sorted(tuple(q) for q in quotes),
    }, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _quotes_on(closes: Dict[str, float], bonds: Dict[str, tuple]) -> List[BondQuote]:
    return [BondQuote(code, *bonds[code], y) for code, y in sorted(closes.items()) if code in bonds]


def build(
    store, rebuild: bool = False, log=print, dates: Optional[Iterable[date]] = None,
    steps: Optional[Sequence[RepoStep]] = None,
) -> Dict[date, str]:
    """store(historical_store.HistoricalStore)のカーブと清算値のそろう全日付について fut_invoice を作る。
    入力が変わった日だけ計算する。dates: 計算する日付を絞る(試し用)。steps: レポの段(省略時はTONA実績から自動)。
    失敗した日 → 内容 を返す。"""
    curve_hashes = store.input_hashes()
    settles_by_contract = {Contract.parse(k): v for k, v in store.fut_settles().items()}
    if not curve_hashes or not settles_by_contract:
        log("インボイススプレッド計算: カーブか先物の清算値が無いためスキップ")
        return {}
    settles_by_date: Dict[date, Dict[Contract, float]] = {}
    for c, prices in settles_by_contract.items():
        for d, p in prices.items():
            settles_by_date.setdefault(d, {})[c] = p
    steps = list(steps) if steps is not None else jf.repo_steps(store.fixings())
    closes = store.jgb_closes_between(min(curve_hashes), max(curve_hashes), jf.DELIVERABLE_PREFIX)
    bonds = {
        b.code: (b.coupon, b.maturity)
        for b in store.jgb_master(date.max) if b.code.upper().startswith(jf.DELIVERABLE_PREFIX)
    }
    existing = {} if rebuild else store.fut_invoice_input_hashes()
    targets = sorted(
        d for d in curve_hashes
        if d in settles_by_date and d in closes and jf.repo_on(steps, d) is not None
    )
    if dates is not None:
        wanted = set(dates)
        targets = [d for d in targets if d in wanted]
    keep: List[date] = []
    built = 0
    failed: Dict[date, str] = {}
    contract_errors: Dict[str, str] = {}
    with store:
        for d in targets:
            quotes = _quotes_on(closes[d], bonds)
            repo = jf.repo_on(steps, d)
            h = input_hash(curve_hashes[d], settles_by_date[d], quotes, repo)
            if existing.get(d) == h:
                keep.append(d)
                continue
            try:
                stored = store.load(d)
                rows, errors = compute_day(Market(d, stored.curve, stored.index), settles_by_date[d], quotes, repo)
            except Exception as e:  # 1日の失敗で全体を止めない
                failed[d] = str(e)
                continue
            store.save_fut_invoice_day(d, rows, h)
            keep.append(d)
            contract_errors.update({f"{d} {c}": m for c, m in errors.items()})
            built += 1
            if built % 100 == 0:
                log(f"  インボイススプレッド 計算中... {built}日分")
        removed = 0 if dates is not None else store.delete_fut_invoice_except(keep)
    log(f"インボイススプレッド計算: 新規/更新 {built}日 / 変更なし {len(keep) - built}日 / "
        f"失敗 {len(failed)}日 / 古い行を削除 {removed}日")
    for d, msg in sorted(failed.items()):
        log(f"  {d}: インボイススプレッド計算の失敗 {msg}")
    for key, msg in sorted(contract_errors.items()):
        log(f"  {key}: インボイススプレッドを計算できない限月 {msg}")
    return failed
