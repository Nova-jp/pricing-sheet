"""
LSEG(Python API、lseg.data)から Tradition の DTIBOR vs TONA のスプレッド(DO spread)の引けを取得する。朝のバッチが使う。

■ 銘柄
  RIC は JPYSB{n}DTO{テナー}S=TRDT(n = 1/3/6 = 1M/3M/6M DTIBOR、単位bp)。BID・ASK(幅10bp)のミッドを使う。
  テナーは 6M・1Y・18M・2Y〜12Y(毎年)・15Y・20Y・25Y・30Y・35Y・40Y(1M/3M/6Mで同じ)。
  ライブ(live_feed.toml の "do")も同じRICを購読する。

■ 引けの定義(仮。2026-11-29 ユーザーと決定)
  TraditionのTIBORには15時の確定値(OISのONIPEにあたる系列)が無いため、日中の履歴(tick)から各日の
  15:00 JST以前の最後のBID・ASKのミッドを、その日の引けの代わりにする。その日にティックが無ければ前の値を持ち越す。
  会社のTIBORの引け値は会社が独自に管理しているので、朝バッチで会社のシートを取り込む形にしたときに
  そちらに置き換える(docs/roadmap.md)。
  LSEGの日中の履歴は約半年分しか無いので、遠い過去は取らない(PositionのMoveに要るのは基準日の値だけ)。

■ 接続
  lseg.data のデスクトップセッション(LSEG Workspace が起動・ログイン済みであること)。
  取得したデータ(LSEGコンテンツ)は data/historical.db にだけ保存し、コミットしない。
"""

import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

INDICES = ("1M", "3M", "6M")  # DTIBORの期間
TENORS = ("6M", "1Y", "18M", "2Y", "3Y", "4Y", "5Y", "6Y", "7Y", "8Y", "9Y", "10Y", "11Y", "12Y",
          "15Y", "20Y", "25Y", "30Y", "35Y", "40Y")
CLOSE_TIME = time(15, 0)  # JST
JST = timezone(timedelta(hours=9), "JST")  # 夏時間が無いので固定(Windowsにtzdataが無い)
CARRY_IN_DAYS = 14  # 取得の最初の日より前から、持ち越す値を探す日数
_TICK_COUNT = 10000  # get_history(tick) 1回の最大件数。これに届いたら取りこぼしとしてエラーにする


class DoSpreadQuote(NamedTuple):
    as_of_date: date
    index: str  # DTIBORの期間(1M/3M/6M)
    tenor: str  # スワップのテナー(RICの表記、例 10Y・18M)
    spread: float  # bp(DTIBOR − TONA)


def ric(index: str, tenor: str) -> str:
    return f"JPYSB{index.upper()[:-1]}DTO{tenor.upper()}S=TRDT"


def tenor_of_pillar(pillar) -> Optional[str]:
    """Positionのピラーの表記(12M・24M・36M・4Y等)→ RICのテナー(1Y・2Y・3Y・4Y)。1年未満・クオートの無い
    テナー(15M・21M等)は None(1年未満のDOは補わない。ユーザー指示、2026-11-26)。"""
    p = str(pillar).strip().upper()
    if len(p) < 2 or p[-1] not in "MY" or not p[:-1].isdigit():
        return None
    n = int(p[:-1])
    months = n if p[-1] == "M" else 12 * n
    if months < 12:
        return None
    t = f"{months // 12}Y" if months % 12 == 0 else f"{months}M"
    return t if t in TENORS else None


def _as_float(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _to_jst(ts) -> datetime:
    """get_history の時刻(tz無しはUTC)→ JSTの datetime。"""
    ts = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(JST)


def closes_from_ticks(ticks: Sequence[Tuple[datetime, Optional[float], Optional[float]]],
                      start: date, end: date) -> Dict[date, float]:
    """(時刻(tz付き), BID, ASK) の並び → start〜endの平日ごとの、15:00 JST以前の最後のミッド(bp)。
    BID・ASKは片方だけのティックもあるので、それぞれ直前の値を持ち越してからミッドを取る。
    その日にティックが無ければ前の日の値を持ち越す。それより前に値が無い日は入れない。"""
    bid = ask = None
    mids: List[Tuple[datetime, float]] = []
    for when, b, a in sorted(ticks, key=lambda x: x[0]):
        bid = b if b is not None else bid
        ask = a if a is not None else ask
        if bid is not None and ask is not None:
            mids.append((when, (bid + ask) / 2))
    result: Dict[date, float] = {}
    i, last = 0, None
    d = start
    while d <= end:
        cutoff = datetime.combine(d, CLOSE_TIME, JST)
        while i < len(mids) and mids[i][0] <= cutoff:
            last = mids[i][1]
            i += 1
        if d.weekday() < 5 and last is not None:
            result[d] = last
        d += timedelta(days=1)
    return result


def _ticks(df) -> List[Tuple[datetime, Optional[float], Optional[float]]]:
    if df is None or df.empty:
        return []
    bids = df["BID"] if "BID" in df.columns else None
    asks = df["ASK"] if "ASK" in df.columns else None
    return [(_to_jst(idx),
             _as_float(bids.iloc[k]) if bids is not None else None,
             _as_float(asks.iloc[k]) if asks is not None else None)
            for k, idx in enumerate(df.index)]


def fetch_closes(start: date, end: date,
                 names: Optional[Sequence[Tuple[str, str]]] = None) -> List[DoSpreadQuote]:
    """start〜endの平日ごとの15:00 JSTの引け(仮、モジュールの説明)。names: (期間, テナー) の並び(既定は全部)。"""
    import lseg.data as ld

    names = list(names or [(i, t) for i in INDICES for t in TENORS])
    utc = timezone.utc
    since = datetime.combine(start - timedelta(days=CARRY_IN_DAYS), time(0), JST).astimezone(utc)
    until = datetime.combine(end, CLOSE_TIME, JST).astimezone(utc)
    quotes: List[DoSpreadQuote] = []
    ld.open_session()
    try:
        for index, tenor in names:
            r = ric(index, tenor)
            df = ld.get_history(r, fields=["BID", "ASK"], interval="tick", count=_TICK_COUNT,
                                start=since.strftime("%Y-%m-%dT%H:%M:%S"), end=until.strftime("%Y-%m-%dT%H:%M:%S"))
            if df is not None and len(df) >= _TICK_COUNT:
                raise RuntimeError(f"{r}: ティックが{_TICK_COUNT}件に届きました(期間を短くしてください)")
            for d, v in closes_from_ticks(_ticks(df), start, end).items():
                quotes.append(DoSpreadQuote(d, index, tenor, v))
    finally:
        ld.close_session()
    return quotes
