"""Neon(読むだけ)から国債の引け値・銘柄・発行量・市中残存額・日銀保有を research/data/neon.db に書き出す。

    python -m research.quant.sources.neon                  # 2021-06-01 以降(足りない分と直近14日を取り直す)
    python -m research.quant.sources.neon --start 2018-01-01

接続文字列は直下の .env の NEON_CONNECTION_STRING(gitignore)。Neon の HTTPS(/sql)で SELECT だけを送る
(psycopg 等のドライバは使わない)。分析は書き出した neon.db だけを読み、Neon には直接行かない。

■ 書き出す表(neon.db)
  bonds          jgb.bond(銘柄。kind=2Y/5Y/10Y/20Y/30Y/40Y/GX…、回号・利率・発行日・償還日)
  closes         bond_data(JSDA 売買参考統計値の平均値。単価は経過利子を含まない)。利付国債・GX債だけ
  market_amount  jgb.market_amount(発行残高・日銀保有(どの基準日の値か boj_date)・市中残存額。億円)
  boj_holdings   boj_holdings(日銀の銘柄別保有、基準日ごと。額面・億円ではなく円)
  supply_event   jgb.supply_event(残高を動かした出来事。入札・流動性供給・新窓販・買入消却、符号つき)
  auction        jgb.auction(入札の結果)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable, List, Sequence
from urllib.parse import urlparse

from engine.common.paths import MAIN_ROOT
from research.quant.paths import NEON_DB_PATH

DEFAULT_START = date(2021, 6, 1)
ENV_PATH = MAIN_ROOT / ".env"
ENV_KEY = "NEON_CONNECTION_STRING"
# 利付国債・GX債の種別(bond_code の末尾4桁)
COUPON_KINDS = ("0042", "0045", "0067", "0069", "0068", "0054", "0057", "0058")
_REFRESH_DAYS = 14

SCHEMA = """
CREATE TABLE IF NOT EXISTS bonds (bond_code TEXT PRIMARY KEY, kind TEXT, series INTEGER, coupon REAL,
    issue_date TEXT, maturity_date TEXT);
CREATE TABLE IF NOT EXISTS closes (trade_date TEXT, bond_code TEXT, coupon REAL, due_date TEXT, price REAL,
    simple_yield REAL, compound_yield REAL, PRIMARY KEY (trade_date, bond_code));
CREATE TABLE IF NOT EXISTS market_amount (trade_date TEXT, bond_code TEXT, outstanding REAL, boj_holding REAL,
    boj_date TEXT, market_amount REAL, PRIMARY KEY (trade_date, bond_code));
CREATE TABLE IF NOT EXISTS boj_holdings (data_date TEXT, bond_code TEXT, face_value REAL,
    PRIMARY KEY (data_date, bond_code));
CREATE TABLE IF NOT EXISTS supply_event (bond_code TEXT, settle_date TEXT, kind TEXT, amount REAL, source TEXT);
CREATE TABLE IF NOT EXISTS auction (bond_code TEXT, auction_date TEXT, issue_date TEXT, method TEXT,
    planned_amount REAL, offered_amount REAL, amount REAL, average_yield REAL, highest_yield REAL);
"""


def _connection_string(path: Path = ENV_PATH) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(ENV_KEY + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"{path} に {ENV_KEY} がありません")


class Neon:
    """読むだけのクライアント(SELECT/WITH 以外は送らない)。"""

    def __init__(self, connection_string: str | None = None):
        self._cs = connection_string or _connection_string()
        self._url = f"https://{urlparse(self._cs).hostname}/sql"

    def query(self, sql: str, params: Sequence = ()) -> List[dict]:
        head = sql.lstrip().lower()
        if not (head.startswith("select") or head.startswith("with")):
            raise ValueError("Neon には SELECT だけを送る")
        req = urllib.request.Request(
            self._url,
            data=json.dumps({"query": sql, "params": list(params)}).encode(),
            headers={"Content-Type": "application/json", "Neon-Connection-String": self._cs,
                     "Neon-Raw-Text-Output": "true", "Neon-Array-Mode": "false"},
        )
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())["rows"]


def _months(start: date, end: date) -> Iterable[tuple]:
    s = start.replace(day=1)
    while s <= end:
        e = (s.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        yield max(s, start), min(e, end)
        s = e + timedelta(days=1)


def _f(v):
    return None if v is None else float(v)


def sync(start: date = DEFAULT_START, end: date | None = None, db_path: Path = NEON_DB_PATH,
         neon: Neon | None = None, log=print) -> Path:
    neon = neon or Neon()
    end = end or date.today()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    kinds = ",".join(f"'{k}'" for k in COUPON_KINDS)

    # 小さい表は全部入れ替える
    rows = neon.query("select bond_code, kind, series, coupon, issue_date::text i, maturity_date::text m from jgb.bond")
    con.execute("DELETE FROM bonds")
    con.executemany("INSERT INTO bonds VALUES (?,?,?,?,?,?)",
                    [(r["bond_code"], r["kind"], int(r["series"]), _f(r["coupon"]), r["i"], r["m"]) for r in rows])
    rows = neon.query("select bond_code, settle_date::text d, kind, amount, source from jgb.supply_event")
    con.execute("DELETE FROM supply_event")
    con.executemany("INSERT INTO supply_event VALUES (?,?,?,?,?)",
                    [(r["bond_code"], r["d"], r["kind"], _f(r["amount"]), r["source"]) for r in rows])
    rows = neon.query("select bond_code, auction_date::text a, issue_date::text i, method, planned_amount, "
                      "offered_amount, amount, average_yield, highest_yield from jgb.auction")
    con.execute("DELETE FROM auction")
    con.executemany("INSERT INTO auction VALUES (?,?,?,?,?,?,?,?,?)",
                    [(r["bond_code"], r["a"], r["i"], r["method"], _f(r["planned_amount"]), _f(r["offered_amount"]),
                      _f(r["amount"]), _f(r["average_yield"]), _f(r["highest_yield"])) for r in rows])
    log(f"銘柄・発行の出来事・入札: 入れ替え済み")

    # 日次の表は、足りない分と直近を月ごとに取る
    for table, date_col in (("closes", "trade_date"), ("market_amount", "trade_date"), ("boj_holdings", "data_date")):
        have = con.execute(f"SELECT min({date_col}), max({date_col}) FROM {table}").fetchone()
        if have[0] is None or date.fromisoformat(have[0]) > start:
            frm = start
        else:
            frm = max(date.fromisoformat(have[1]) - timedelta(days=_REFRESH_DAYS), start)
        con.execute(f"DELETE FROM {table} WHERE {date_col} >= ?", (frm.isoformat(),))
        n = 0
        for s, e in _months(frm, end):
            if table == "closes":
                rows = neon.query(
                    "select trade_date::text d, bond_code, coupon_rate, due_date::text m, ave_price, ave_simple_yield, "
                    f"ave_compound_yield from bond_data where trade_date between $1 and $2 and right(bond_code,4) in ({kinds})",
                    [s.isoformat(), e.isoformat()])
                data = [(r["d"], r["bond_code"], _f(r["coupon_rate"]), r["m"], _f(r["ave_price"]),
                         _f(r["ave_simple_yield"]), _f(r["ave_compound_yield"])) for r in rows]
                con.executemany("INSERT OR REPLACE INTO closes VALUES (?,?,?,?,?,?,?)", data)
            elif table == "market_amount":
                rows = neon.query(
                    "select trade_date::text d, bond_code, outstanding, boj_holding, boj_date::text b, market_amount "
                    f"from jgb.market_amount where trade_date between $1 and $2 and right(bond_code,4) in ({kinds})",
                    [s.isoformat(), e.isoformat()])
                data = [(r["d"], r["bond_code"], _f(r["outstanding"]), _f(r["boj_holding"]), r["b"],
                         _f(r["market_amount"])) for r in rows]
                con.executemany("INSERT OR REPLACE INTO market_amount VALUES (?,?,?,?,?,?)", data)
            else:
                rows = neon.query(
                    "select data_date::text d, bond_code, face_value from boj_holdings where data_date between $1 and $2",
                    [s.isoformat(), e.isoformat()])
                data = [(r["d"], r["bond_code"], _f(r["face_value"])) for r in rows]
                con.executemany("INSERT OR REPLACE INTO boj_holdings VALUES (?,?,?)", data)
            n += len(data)
        con.commit()
        log(f"{table}: {frm}〜{end} を {n}行")
    con.commit()
    con.close()
    return db_path


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    p.add_argument("--db", type=Path, default=NEON_DB_PATH)
    a = p.parse_args(argv)
    sync(a.start, db_path=a.db)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
