"""
保存済みの日次カーブで、多数のFwdスワップレートを日付ごとに評価する部品(分析ブックのvol・fwdが共有)と、
Fwdの銘柄名(NyMy)・今日の取引(分析ブックのFwdMonitorとPositionSheetが共有)。

■ 速くするための工夫(結果は swap_pricer.par_rate と同じ。tests/test_vol.py・tests/test_fwd.py)
  カーブを差し替え可能なハンドルに載せ、同じ取引条件のスワップは1回だけ組んで、日付ごとに
  ハンドルを当日のカーブにつなぎ替えて fairRate を読む。スワップの組み方は swap_pricer._build_swap
  をそのまま使う。
"""

import re
from datetime import date
from typing import Dict, Iterable, List, Sequence, Tuple

import QuantLib as ql

from engine.common.conventions import forward_start_date
from engine.common.curve import spot_date_for
from engine.common.swap_pricer import PAY, _build_swap
from engine.common.terms import STANDARD, SwapTerms

_LABEL = re.compile(r"^(\d+[MY])X?(\d+[MY])$")


class ForwardPricer:
    """同じ取引条件(SwapTerms)のスワップを使い回して、日付ごとのFwdスワップレートを読む。"""

    def __init__(self) -> None:
        self.handle = ql.RelinkableYieldTermStructureHandle()
        self.index = ql.Tonar(self.handle)
        self.engine = ql.DiscountingSwapEngine(self.handle)
        self.swaps: Dict[SwapTerms, ql.OvernightIndexedSwap] = {}

    def set_curve(self, as_of_date: date, curve: ql.YieldTermStructureHandle) -> None:
        ql.Settings.instance().evaluationDate = ql.Date.from_date(as_of_date)
        self.handle.linkTo(curve.currentLink())

    def swap(self, terms: SwapTerms) -> ql.OvernightIndexedSwap:
        """その取引条件のスワップ(初回だけ組む。評価は今つないでいるカーブ)。"""
        swap = self.swaps.get(terms)
        if swap is None:
            swap = _build_swap(self.index, terms, 1.0, PAY, 0.0)
            swap.setPricingEngine(self.engine)
            self.swaps[terms] = swap
        return swap

    def rate(self, terms: SwapTerms) -> float:
        """Fwdスワップレート(%)。"""
        return self.swap(terms).fairRate() * 100.0

    def keep_only(self, terms: Iterable[SwapTerms]) -> None:
        keep = set(terms)
        for key in [k for k in self.swaps if k not in keep]:
            del self.swaps[key]


def last_date(terms: SwapTerms) -> date:
    """カーブを読み出す範囲の目安(満期日。tenor指定なら起算日+tenor、休日調整前)。"""
    if terms.end is not None:
        return terms.end
    return (ql.Date.from_date(terms.start) + ql.PeriodParser.parse(terms.tenor.upper())).to_date()


def parse_label(label) -> Tuple[str, str]:
    """「N先M年」(例 5y5y・1y1y。5Yx5Yも可)→ ("5Y", "5Y")。"""
    m = _LABEL.match(str(label).strip().upper().replace(" ", ""))
    if m is None:
        raise ValueError(f"銘柄は「何年先+何年」で指定してください(例 5y5y・1y1y): {label!r}")
    return m.group(1), m.group(2)


def label_name(label) -> str:
    """表示用の名前(例 5y5y)。"""
    start, tail = parse_label(label)
    return f"{start}{tail}".lower()


def live_terms(labels: Sequence[str], as_of_date: date) -> List[SwapTerms]:
    """ライブ(今日のカーブ)で評価する取引(今日のスポット日+N年からM年。基準日=今日の3方式と同じ取引)。"""
    spot = spot_date_for(as_of_date)
    return [SwapTerms(forward_start_date(spot, e), STANDARD, tenor=t) for e, t in map(parse_label, labels)]
