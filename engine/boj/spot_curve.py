"""
配布用の単独ブック BojSpotCurve.xlsx(Excelの数式だけで動く。Python・LSEG・VBAなし)と同じ組み方で、
BOJ会合スワップとフォワード(1y1y・2y1y・3y1y・任意の節目)から4年までのスポットカーブを組む参照実装。
ブックはこのモジュールを使わない。ブックの値がQuantLibと一致することを確かめるため(tools/boj_spot_curve_book.py
の verify)と、組み方そのものが入力をQuantLibの評価で機械精度で戻すことのテスト(tests/test_boj_spot_curve.py)に使う。

■ 日付(ブックの数式と同じ。QuantLibのOISのスケジュールと一致することをテストで確かめる)
  - スポット日 = 評価日を翌営業日に調整してから2営業日後(curve._standard_spot_date と同じ)
  - 会合期間: 会合の決定日の一覧から作る。RD=スポット日→会合1の決定日、M{n}=会合nの決定日の翌営業日→
    会合n+1の決定日(engine/boj/meeting_curve.py・LSEGの GV1_DATE/GV2_DATE と同じ決まり)。
    レートか決定日の欠けた行以降は使わない
  - フォワード等(quote): 起算の月数 sm・長さの月数 lm。休日調整前の起算日 U = スポット日 + sm か月、
    利払い日 = U + 12k か月(k=1,2,…、最後は U + lm か月)を、それぞれ修正翌営業日に調整する。
    年1回払い・ACT/365F・月末ルールなし(ql.MakeOIS のフォワードスタートと同じ)

■ カーブ(DFの対数線形補間=節目の間はフォワード一定。反復なしの閉じた式で入力がぴったり戻る)
  DF(スポット日)=1 から節目のDFを順に決める。
  1. 会合期間: DF(満期) = DF(起算) / (1 + r × 日数/365)。決定日当日の夜(期間の隙間)は直前の期間の
     フォワードを延ばす(meeting_curve.py と同じ)
  2. quote(満期の早い順): 最後の節目 L から満期 E までをフォワード一定の1区間として解く。
     - 起算日 S ≤ L: 満期以外の利払い日が全て L 以前なら
       DF(E) = (DF(S) − r Σ_{満期以外} τ_i DF(c_i)) / (1 + r τ_満期)
     - S > L で1回払い: f = ln(1 + r τ) / τ(S→E)、DF(E) = DF(L) exp(−f (E − L)/365)
     - 満期が L 以前: 既に決まったカーブの中にあるので使わない(Inside curve)
     - それ以外(L より後ろに利払い日が2つ以上): 閉じた式で解けないので使わない(Not solvable)
  最後の節目より先は外挿しない。
"""

import math
from datetime import date
from typing import List, NamedTuple, Optional, Sequence, Tuple

import QuantLib as ql

from engine.common.conventions import CALENDAR
from engine.common.curve import spot_date_for

STATUS_USED = "Used"
STATUS_INSIDE = "Inside curve (not used)"
STATUS_NOT_SOLVABLE = "Not solvable (not used)"


class MeetingSwap(NamedTuple):
    label: str
    start: date
    end: date
    rate: float  # %


class Quote(NamedTuple):
    label: str
    start_months: int
    length_months: int
    rate: Optional[float]  # %。None は未入力(任意の行)


class QuoteResult(NamedTuple):
    quote: Quote
    dates: Tuple[date, ...]  # 調整後の起算日・利払い日(最後が満期)
    status: str  # 未入力なら ""


class SpotCurve(NamedTuple):
    trade_date: date
    spot_date: date
    meetings: Tuple[MeetingSwap, ...]
    quotes: Tuple[QuoteResult, ...]
    node_dates: Tuple[date, ...]
    node_log_dfs: Tuple[float, ...]  # ln DF(DF(スポット日)=1)

    def log_df(self, d: date) -> float:
        """節目の間はDFの対数を日数で線形補間。スポット日より前・最後の節目より後はエラー。"""
        ds, ls = self.node_dates, self.node_log_dfs
        if d < ds[0] or d > ds[-1]:
            raise ValueError(f"{d} はカーブの範囲({ds[0]}〜{ds[-1]})の外です")
        for i in range(len(ds) - 1, -1, -1):
            if ds[i] <= d:
                break
        if ds[i] == d:
            return ls[i]
        return ls[i] + (ls[i + 1] - ls[i]) * (d - ds[i]).days / (ds[i + 1] - ds[i]).days

    def quantlib_curve(self) -> ql.YieldTermStructureHandle:
        """QuantLibのカーブ(評価日=取引日。取引日→スポット日はDF=1のまま)。"""
        dates = list(self.node_dates)
        dfs = [math.exp(x) for x in self.node_log_dfs]
        if self.trade_date < self.spot_date:
            dates.insert(0, self.trade_date)
            dfs.insert(0, 1.0)
        curve = ql.DiscountCurve([ql.Date.from_date(d) for d in dates], dfs, ql.Actual365Fixed(), CALENDAR)
        return ql.YieldTermStructureHandle(curve)


def _adjust(d: date) -> date:
    return CALENDAR.adjust(ql.Date.from_date(d), ql.ModifiedFollowing).to_date()


def _add_months(d: date, months: int) -> date:
    return (ql.Date.from_date(d) + ql.Period(months, ql.Months)).to_date()


def quote_dates(spot: date, start_months: int, length_months: int) -> Tuple[date, ...]:
    """調整後の起算日と利払い日(年1回払い、最後は満期)。"""
    if length_months <= 0 or start_months < 0:
        raise ValueError(f"起算の月数・長さの月数が不正です: {start_months}, {length_months}")
    unadjusted = _add_months(spot, start_months)
    n = -(-length_months // 12)
    ends = [_adjust(_add_months(unadjusted, min(12 * k, length_months))) for k in range(1, n + 1)]
    return (_adjust(unadjusted), *ends)


def meeting_swaps(spot: date, decisions: Sequence[Optional[date]], rates: Sequence[Optional[float]],
                  labels: Optional[Sequence[str]] = None) -> Tuple[MeetingSwap, ...]:
    """決定日とレートの列 → 会合期間。値か決定日の欠けた行・決定日が順に並ばない行以降は使わない。"""
    out: List[MeetingSwap] = []
    prev_decision: Optional[date] = None
    for i, (decision, rate) in enumerate(zip(decisions, rates)):
        if decision is None or rate is None:
            break
        if decision <= (spot if prev_decision is None else prev_decision):
            break
        start = spot if prev_decision is None else CALENDAR.advance(
            ql.Date.from_date(prev_decision), 1, ql.Days).to_date()
        label = labels[i] if labels else ("RD" if i == 0 else f"M{i}")
        out.append(MeetingSwap(label, start, decision, rate))
        prev_decision = decision
    return tuple(out)


def build_spot_curve(trade_date: date, decisions: Sequence[Optional[date]], meeting_rates: Sequence[Optional[float]],
                     quotes: Sequence[Quote]) -> SpotCurve:
    spot = spot_date_for(trade_date)
    meetings = meeting_swaps(spot, decisions, meeting_rates)

    dates: List[date] = [spot]
    logs: List[float] = [0.0]
    forward: Optional[float] = None
    for m in meetings:
        tau = (m.end - m.start).days / 365.0
        f = math.log(1.0 + m.rate / 100.0 * tau) / tau
        if m.start > dates[-1]:
            logs.append(logs[-1] - forward * (m.start - dates[-1]).days / 365.0)
            dates.append(m.start)
        logs.append(logs[-1] - f * tau)
        dates.append(m.end)
        forward = f

    entered = [(q, quote_dates(spot, q.start_months, q.length_months)) for q in quotes if q.rate is not None]
    entered.sort(key=lambda qd: qd[1][-1])  # 満期の早い順(同じ満期は入力の順)
    status_of = {}
    for q, ds in entered:
        last = dates[-1]
        start, end, r = ds[0], ds[-1], q.rate / 100.0
        if end <= last:
            status_of[id(q)] = STATUS_INSIDE
            continue
        curve = SpotCurve(trade_date, spot, meetings, (), tuple(dates), tuple(logs))
        if start > last:
            if len(ds) != 2:
                status_of[id(q)] = STATUS_NOT_SOLVABLE
                continue
            tau = (end - start).days / 365.0
            f = math.log(1.0 + r * tau) / tau
            log_end = logs[-1] - f * (end - last).days / 365.0
        else:
            if any(c > last for c in ds[1:-1]):
                status_of[id(q)] = STATUS_NOT_SOLVABLE
                continue
            known = sum((ds[i] - ds[i - 1]).days / 365.0 * math.exp(curve.log_df(ds[i])) for i in range(1, len(ds) - 1))
            tau_last = (end - ds[-2]).days / 365.0
            log_end = math.log((math.exp(curve.log_df(start)) - r * known) / (1.0 + r * tau_last))
        dates.append(end)
        logs.append(log_end)
        status_of[id(q)] = STATUS_USED

    results = tuple(
        QuoteResult(q, quote_dates(spot, q.start_months, q.length_months), status_of.get(id(q), "")) for q in quotes
    )
    return SpotCurve(trade_date, spot, meetings, results, tuple(dates), tuple(logs))


def par_rate(curve: SpotCurve, start_months: int, length_months: int) -> float:
    """年1回払いのOISのパーレート(%)。ブックの数式と同じ式(QuantLibの評価と一致することはテストで確かめる)。"""
    ds = quote_dates(curve.spot_date, start_months, length_months)
    dfs = [math.exp(curve.log_df(d)) for d in ds]
    annuity = sum((ds[i] - ds[i - 1]).days / 365.0 * dfs[i] for i in range(1, len(ds)))
    return (dfs[0] - dfs[-1]) / annuity * 100.0


def japan_holidays(start: date, end: date) -> List[date]:
    """ブックの休日の表(ql.Japan()の平日の休日)。土日はブックの WORKDAY.INTL が除く。"""
    return [d.to_date() for d in ql.Calendar.holidayList(CALENDAR, ql.Date.from_date(start), ql.Date.from_date(end), False)]


def output_tenors() -> List[Tuple[str, int]]:
    """ブックに出すスポットのテナー(表記, 月数)。"""
    months = [(f"{m}M", m) for m in range(1, 12)]
    return months + [("1Y", 12), ("15M", 15), ("18M", 18), ("21M", 21), ("2Y", 24), ("3Y", 36), ("4Y", 48)]


__all__ = [
    "MeetingSwap", "Quote", "QuoteResult", "SpotCurve", "build_spot_curve", "meeting_swaps", "quote_dates",
    "par_rate", "japan_holidays", "output_tenors", "STATUS_USED", "STATUS_INSIDE", "STATUS_NOT_SOLVABLE",
]
