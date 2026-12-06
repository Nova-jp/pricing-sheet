"""
長期国債先物のCTD(最割安銘柄)とレポの推定を、DBの引けから決める(PositionSheet・BondOption.xlsmで共用)。

  - CTD = 基準日の受渡適格銘柄のうち、ネットベーシスが最小の銘柄(jgb_futures.basis_table・cheapest)。
    引け値は基準日のもの(DBの jgb_closes)だけを使う。
  - レポ = TONA実績の段(jgb_futures.repo_steps。利上げ・利下げの水準の変わり目だけで変わる階段)の、基準日の値。
    FutBasisシート(SwapAnalysis.xlsm)の自動の段と同じ作り方。
規則(受渡適格・交換係数・ベーシス)は engine/common/jgb_futures.py。
"""

from datetime import date
from typing import NamedTuple, Optional

from engine.common import jgb_futures


def ctd_row(store, contract: jgb_futures.Contract, futures_price: float, base_date: date,
            repo: float) -> jgb_futures.BasisRow:
    """基準日の受渡適格銘柄(DBの基準日の引け値)からCTDを決める。引け値が無ければエラー。"""
    quotes = [
        jgb_futures.BondQuote(b.code, b.coupon, b.maturity, b.close_yield)
        for b in store.jgb_master(base_date)
        if b.code.upper().startswith(jgb_futures.DELIVERABLE_PREFIX) and b.close_date == base_date
    ]
    row = jgb_futures.cheapest(jgb_futures.basis_table(contract, futures_price, base_date, quotes, repo))
    if row is None:
        raise ValueError(f"{contract.label}限の受渡適格銘柄の{base_date}の引け値がDBにありません")
    return row


class TonaRepo(NamedTuple):
    rate: float  # %
    step_start: date  # その段の最初の日
    as_of: date  # 使ったTONA実績の最後の日


def tona_repo(fixings, until: date) -> TonaRepo:
    """until 以前のTONA実績から作った段の、最後の実績の日の値。実績が無ければエラー。"""
    past = {d: r for d, r in fixings.items() if d <= until}
    if not past:
        raise ValueError(f"{until}以前のTONA実績がDBにありません")
    last = max(past)
    steps = jgb_futures.repo_steps(past)
    step = [s for s in steps if s.start <= last][-1]
    return TonaRepo(step.rate, step.start, last)


def settle_before(settles: dict, contract: jgb_futures.Contract, trade_date: date) -> Optional[tuple]:
    """(基準日, 清算値) = その限月の、取引日より前で直近の清算値(DBは昨日までの引け)。無ければ None。"""
    prices = settles.get(contract.label, {})
    past = [d for d in prices if d < trade_date]
    if not past:
        return None
    base = max(past)
    return base, prices[base]
