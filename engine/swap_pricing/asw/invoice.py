"""
ASWPricerシートの上の欄の、長期国債先物のインボイススプレッド(UDF AswInvoiceTable の本体)。
定義(先物インプライド複利 − フォワードMMS、CTD = ネットベーシス最小)は engine/common/invoice_spread.py。

■ 1行の流れ(1行 = 1限月)
  contract("C1"・"C2" = 評価日の期近・期先、または "2026-12")→ 限月
  → lseg delivery(フィードの DELIV_DATE)があれば、規則の受渡日と同じかを確かめる(JGBc1 等が思っている限月か)
  → CTD: ctd override があればその銘柄、無ければ受渡適格銘柄の評価日以前で直近の引け値・レポ(repo override、
    空欄は評価日以前で直近のTONA実績)・先物価格でネットベーシス最小の銘柄
  → 先物インプライド複利、フォワードMMS(PA/SA)。カーブはASW表と同じ(TAKE(カーブ用の範囲#,,3))
  → リファレンス: CTDの償還日に一番近い年限(1Y以上)のスポットのスワップとそのレート(ref tenor・ref rate。
    engine/common/reference_rate.py。フォワードではなく今のスポット)と、同じテナーの評価日以前で直近のDBの引け
    (ref close。前日引けからの差(bp)はシートの式)
  → 引け(close): 朝バッチがDBの fut_invoice に置いた、評価日以前で直近のその限月の値(CTDはその日のもの)
  インボイススプレッド(bp)= (implied yield − mms)×100、引けとの差はシートの式で計算する。
"""

from datetime import date
from typing import Dict, List, Optional, Sequence

from engine.common import invoice_spread, reference_rate, udf_common
from engine.common import jgb_futures as jf
from engine.common.jgb_futures import BondQuote
from engine.swap_pricing.pricing.table import columns

INPUT_COLUMNS = ("contract", "futures price", "lseg delivery", "ctd override", "repo override")
OUTPUT_HEADER = (
    "contract month", "delivery", "ctd", "coupon", "maturity", "cf", "invoice price", "implied yield",
    "swap start", "swap end", "mms pa", "mms sa", "repo", "net basis",
    "close date", "close settle", "close ctd", "close implied yield", "close mms pa", "close mms sa",
    "ref tenor", "ref rate", "ref close", "message",
)
_OUT = {name: i for i, name in enumerate(OUTPUT_HEADER)}


def _number(value, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}が数値ではありません: {value!r}") from None


def _latest_fixing(fixings: Dict[date, float], as_of: date) -> float:
    earlier = [d for d in fixings if d <= as_of]
    if not earlier:
        raise ValueError(f"{as_of} 以前のTONA実績がDBにありません(repo overrideにレポを入れてください)")
    return fixings[max(earlier)]


def _deliverables(master, contract) -> List[BondQuote]:
    """受渡適格銘柄の、評価日以前で直近の引け値(master: store.jgb_master(評価日))。"""
    return [
        BondQuote(b.code, b.coupon, b.maturity, b.close_yield)
        for b in master
        if b.close_yield is not None and jf.is_deliverable(b.code, b.maturity, contract)
    ]


def price_row(row: Sequence, col, market, master, fixings, closes, reference=None, close_quotes=None) -> list:
    get = lambda name: row[col[name]]  # noqa: E731
    result = [""] * len(OUTPUT_HEADER)
    put = lambda name, value: result.__setitem__(_OUT[name], value)  # noqa: E731
    if udf_common._is_blank(get("contract")):
        return result
    try:
        as_of = market.valuation_date
        contract = invoice_spread.resolve_contract(get("contract"), as_of)
        put("contract month", contract.label)
        delivery = jf.delivery_date(contract)
        put("delivery", delivery)
        if not udf_common._is_blank(get("lseg delivery")):
            lseg = udf_common._to_date(get("lseg delivery"))
            if lseg != delivery:
                raise ValueError(
                    f"LSEGの受渡日 {lseg} が {contract.label}限の受渡日 {delivery} と違います(先物のRICの限月を確認)"
                )
        _put_close(put, closes.get(contract.label))
        if udf_common._is_blank(get("futures price")):
            raise ValueError("先物価格(futures price)がありません")
        price = _number(get("futures price"), "futures price")
        repo = (
            _latest_fixing(fixings, as_of) if udf_common._is_blank(get("repo override"))
            else _number(get("repo override"), "repo override")
        )
        put("repo", repo)
        quotes = _deliverables(master, contract)
        if udf_common._is_blank(get("ctd override")):
            ctd = jf.cheapest(jf.basis_table(contract, price, as_of, quotes, repo))
            if ctd is None:
                raise ValueError(f"{contract.label}限の受渡適格銘柄の引け値がDBにありません")
        else:
            code = str(get("ctd override")).strip().upper()
            ctd = next((r for r in jf.basis_table(contract, price, as_of, quotes, repo) if r.code == code), None)
            if ctd is None:
                raise ValueError(f"{code} は {contract.label}限の受渡適格銘柄ではないか、引け値がDBにありません")
        put("net basis", ctd.net_basis)
        inv = invoice_spread.invoice_spread(market, contract, price, invoice_spread.ctd_quote(ctd))
    except Exception as e:
        put("message", str(e))
        return result
    for name, value in (
        ("ctd", inv.code), ("coupon", inv.coupon), ("maturity", inv.maturity), ("cf", inv.conversion_factor),
        ("invoice price", inv.invoice_price), ("implied yield", inv.implied_yield),
        ("swap start", inv.swap_start), ("swap end", inv.swap_end), ("mms pa", inv.mms_pa), ("mms sa", inv.mms_sa),
    ):
        put(name, value)
    ref = reference(inv.maturity) if reference is not None else None
    if ref is not None:
        put("ref tenor", ref.tenor)
        put("ref rate", ref.rate)
        ref_close = reference_rate.close_rate(ref.tenor, close_quotes or {})
        if ref_close is not None:
            put("ref close", ref_close)
    return result


def _put_close(put, points: Optional[Dict[date, tuple]]) -> None:
    if not points:
        return
    d = max(points)
    settle, _, ctd, implied, pa, sa = points[d]
    for name, value in (
        ("close date", d), ("close settle", settle), ("close ctd", ctd), ("close implied yield", implied),
        ("close mms pa", pa), ("close mms sa", sa),
    ):
        put(name, value)


def price_table(table: Sequence[Sequence], market, store, reference=None) -> List[list]:
    """table: 見出し行+限月の行。見出し行+行ごとの結果(行の並びは入力と同じ)を返す。
    market: 評価日のカーブ(CurveSet.base)。reference: 償還日 → reference_rate.ReferenceRate(None なら出さない)。store: 銘柄情報・引け値・TONA実績・fut_invoice・ref closeの生レートを読むDB(開いたもの)。"""
    rows = [list(r) if r is not None else [] for r in (table or [])]
    if not rows:
        raise ValueError("インボイススプレッドの表が空です")
    col = columns(rows[0], INPUT_COLUMNS)
    width = len(rows[0])
    fixings = store.fixings()
    closes = store.fut_invoice(market.valuation_date)
    master = store.jgb_master(market.valuation_date)
    close_date = store.quotes_last_date(market.valuation_date) if reference is not None else None
    close_quotes = store.quotes_on(close_date) if close_date is not None else {}
    return [list(OUTPUT_HEADER)] + [
        price_row(r + [None] * (width - len(r)), col, market, master, fixings, closes, reference, close_quotes)
        for r in rows[1:]
    ]
