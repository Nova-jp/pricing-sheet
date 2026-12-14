"""LSEG(Python API)から OIS の引け値と TONA 実績を取り、本体と同じ引き方でカーブを作って
research/data/swap.db(HistoricalStore と同じ形式)に保存する。

    python -m research.quant.sources.lseg_swaps            # 2022-01-04 から昨日まで(足りない日だけ取る)
    python -m research.quant.sources.lseg_swaps --start 2022-01-04 --rebuild

■ 系列はブックと同じ
  1M〜40Y は JP{テナー}ONIPE=TRDT の MID_PRICE(15時ごろの引けの確定値。historical_data.xlsx の Mid と同じ)、
  O/N は TONA 実績 JPONMU=RR の FIXING_1。1W(JP1WONI=TRDT)は API の履歴に MID_PRICE が無いので使わない
  (カーブは 1M 以降と O/N で引く。1W の有無は 1M より先の値にはほとんど効かない)。
  テナーの選び方・引き方は historical_curve.toml(本体の朝バッチと同じ設定)、ブートストラップは
  engine.common.curve.CURVE_BUILDERS。保存は engine.common.historical_store。
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List

import QuantLib as ql

from engine.common.conventions import CALENDAR
from engine.common.curve import get_curve_builder
from engine.common.historical_store import HistoricalStore, discount_grid
from engine.common.morning_batch import DEFAULT_CONFIG, ON_TENOR, input_hash, load_config, select_quotes
from research.quant.paths import SWAP_DB_PATH

DEFAULT_START = date(2022, 1, 4)
FIXING_RIC = "JPONMU=RR"
_CHUNK_DAYS = 365  # 1回の要求の期間(行数の上限に当たらないように)


def ric(tenor: str) -> str:
    return f"JP{tenor}ONIPE=TRDT"


def _fetch(start: date, end: date, tenors: List[str], log=print):
    import lseg.data as ld

    mids: Dict[date, Dict[str, float]] = {}
    fixings: Dict[date, float] = {}
    rics = {ric(t): t for t in tenors}
    ld.open_session()
    try:
        s = start
        while s <= end:
            e = min(end, s + timedelta(days=_CHUNK_DAYS - 1))
            df = ld.get_history(list(rics), fields=["MID_PRICE"], start=s.isoformat(), end=e.isoformat())
            if df is not None and len(df):
                for col in df.columns:
                    name = col[0] if isinstance(col, tuple) else col
                    for ts, v in df[col].dropna().items():
                        mids.setdefault(ts.date(), {})[rics[name]] = float(v)
            fx = ld.get_history(FIXING_RIC, fields=["FIXING_1"], start=s.isoformat(), end=e.isoformat())
            if fx is not None and len(fx):
                for ts, v in fx.iloc[:, 0].dropna().items():
                    fixings[ts.date()] = float(v)
            log(f"取得 {s}〜{e}: スワップ {len(mids)}日 / TONA {len(fixings)}日(累計)")
            s = e + timedelta(days=1)
    finally:
        ld.close_session()
    return mids, fixings


def sync(start: date = DEFAULT_START, end: date | None = None, db_path: Path = SWAP_DB_PATH,
         rebuild: bool = False, log=print) -> HistoricalStore:
    """足りない日を LSEG から取り、入力の変わった日のカーブを作る。"""
    end = end or date.today() - timedelta(days=1)  # 本体と同じく昨日の引けまで
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = HistoricalStore(db_path)
    config = load_config(DEFAULT_CONFIG)
    tenors = [t for t in config.tenors if t not in (ON_TENOR, "1W")]
    have = set(store.quotes())
    if rebuild or not have or min(have) > start:
        fetch_from = start
    else:  # 直近は値が後から直ることがあるので、最後の日の10日前から取り直す
        fetch_from = max(max(have) - timedelta(days=10), start)
    mids, fixings = _fetch(fetch_from, end, tenors, log)
    store.save_quotes(mids)
    store.save_fixings(fixings)

    builder = get_curve_builder(config.builder)
    quotes, fixes = store.quotes(), store.fixings()
    existing = {} if rebuild else store.input_hashes()
    built, failed = 0, {}
    for as_of in sorted(quotes):
        if as_of < start or not CALENDAR.isBusinessDay(ql.Date.from_date(as_of)):
            continue
        selected, missing = select_quotes(quotes[as_of], fixes.get(as_of), config.tenors)
        h = input_hash(config.builder, selected)
        if existing.get(as_of) == h:
            continue
        try:
            result = builder(as_of, selected)
            store.save_curve(as_of, config.builder, h, result.used_tenors, missing + result.skipped_tenors,
                             discount_grid(result.curve, as_of))
            built += 1
        except Exception as e:  # 1日の失敗で止めない
            failed[as_of] = str(e)
    log(f"カーブ: {built}日作成 / 失敗 {len(failed)}日 / 保存済み {len(store.dates())}日")
    for d, msg in list(failed.items())[:10]:
        log(f"  失敗 {d}: {msg}")
    return store


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    p.add_argument("--end", type=date.fromisoformat, default=None)
    p.add_argument("--db", type=Path, default=SWAP_DB_PATH)
    p.add_argument("--rebuild", action="store_true")
    a = p.parse_args(argv)
    sync(a.start, a.end, a.db, a.rebuild)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
