"""
LSEG(Python API、lseg.data)のティックの履歴から、日中の最後の約定と、その時刻の直前の先物の約定を読む。

FutOption.xlsm の約定時刻・約定時のボラ(FutOptTrades)が使う。日中のUDFはDBとフィードだけを読む決まりの例外で、
UDFの中からLSEGを読む(2026-12-14、ユーザー決定。理由は docs/decisions.md の「日中のUDFからLSEGを読む」)。
呼ぶのは出来高(ACVOL_1)が増えた行だけ(呼ぶ側がキャッシュする)。

  - lseg.data のデスクトップセッション(LSEG Workspace が起動・ログイン済みであること。アプリキーは不要)。
    UDFサーバのプロセスで1回だけ開き、開いたままにする(開くのに数秒かかるため)。失敗したら開き直して1回だけやり直す。
  - get_history(interval="tick") の時刻はUTC(tz無し)。ここでJSTに直し、tz無しの datetime で返す(Excelのセルに入れるため)。
  - 約定は EVENT_TYPE が "trade" の行(板寄せ・清算値の行 "auction"・"settlement price" は約定に数えない)。
"""

import math
import threading
from datetime import datetime, timedelta, timezone
from typing import List, NamedTuple, Optional, Sequence

JST = timezone(timedelta(hours=9))
TICK_COUNT = 10000  # get_history(tick) 1回の最大件数
FUTURES_WINDOW = timedelta(minutes=10)  # 約定時の先物をまず探す長さ(約定の前のこの長さのティックを読む)

_lock = threading.Lock()
_opened = False


class Trade(NamedTuple):
    time: datetime  # 約定時刻(JST、tz無し)
    price: float
    size: Optional[float]  # 枚数(無ければ None)


def _as_float(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def to_jst(ts) -> datetime:
    """get_history の時刻(tz無しはUTC)→ JSTの tz無しの datetime。"""
    ts = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(JST).replace(tzinfo=None)


def _utc_text(when: datetime) -> str:
    """JSTの tz無しの datetime → get_history の start・end に渡すUTCの文字列。"""
    return when.replace(tzinfo=JST).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _column(df, name: str) -> Sequence:
    return list(df[name]) if df is not None and name in df.columns else [None] * (0 if df is None else len(df))


def trades_from_frame(df) -> List[Trade]:
    """get_history の表 → 約定(時刻の順)。"""
    if df is None or len(df) == 0:
        return []
    events, prices, sizes = _column(df, "EVENT_TYPE"), _column(df, "TRDPRC_1"), _column(df, "TRDVOL_1")
    out = []
    for idx, ev, p, s in zip(df.index, events, prices, sizes):
        price = _as_float(p)
        if str(ev).strip().lower() == "trade" and price is not None:
            out.append(Trade(to_jst(idx), price, _as_float(s)))
    return sorted(out, key=lambda t: t.time)


def _ld():
    """開いたままのデスクトップセッション。"""
    global _opened
    import lseg.data as ld

    if not _opened:
        ld.open_session()
        _opened = True
    return ld


def _history(ric: str, fields: List[str], since: datetime, until: datetime):
    global _opened
    with _lock:
        for attempt in (1, 2):
            try:
                return _ld().get_history(ric, fields=fields, interval="tick", count=TICK_COUNT,
                                         start=_utc_text(since), end=_utc_text(until))
            except Exception:
                if attempt == 2:
                    raise
                try:  # セッションが切れていれば開き直す
                    import lseg.data as ld
                    ld.close_session()
                except Exception:
                    pass
                _opened = False


def last_trade(ric: str, since: datetime, until: datetime) -> Optional[Trade]:
    """since〜until(JST)の最後の約定。無ければ None。"""
    trades = trades_from_frame(_history(ric, ["TRDPRC_1", "TRDVOL_1", "EVENT_TYPE"], since, until))
    return trades[-1] if trades else None


def last_trade_at(ric: str, when: datetime, since: datetime) -> Optional[Trade]:
    """when(JST)以前の最後の約定(約定時の先物に使う)。まず when の前 FUTURES_WINDOW を読み、無ければ since から読む。"""
    fields = ["TRDPRC_1", "TRDVOL_1", "EVENT_TYPE"]
    until = when + timedelta(milliseconds=1)
    start = max(since, when - FUTURES_WINDOW)
    trades = trades_from_frame(_history(ric, fields, start, until))
    if not trades and start > since:
        trades = trades_from_frame(_history(ric, fields, since, until))
    trades = [t for t in trades if t.time <= when]
    return trades[-1] if trades else None
