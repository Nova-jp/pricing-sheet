"""
DBにまだ無い新発債(と入札前の銘柄)の銘柄情報を、手元のファイル data/new_issues.toml から読む。

■ 何のためか
  銘柄情報(利率・償還日)は朝のバッチがLSEGの検索APIから data/historical.db に入れる(jgb_source)。
  入札の直後〜LSEGに載ってバッチが取り込むまでの数日と、入札前(WI、利率は未定)の銘柄はDBに無いので、
  その間だけ手で書いた銘柄情報と引け値(WIの引け等)を使う。BondOption・ASWPricer・PositionSheet(現物)が
  同じファイルを読む(ブックごとに入れ直さない。2026-12-20 ユーザー判断)。引け値が入れば、各シートは
  DBの銘柄と同じ式(引け値+スライド)のまま動く。

■ 置き場所
  メインの作業ツリーの data/new_issues.toml(live.db と同じ。worktreeのコードも同じファイルを読む)。
  入札のたびに書き換える手元の入力なので git では管理しない(.gitignore)。無ければ新発債なしとして扱う。

    [[bond]]
    code = "JB382"          # 銘柄コード(年限の記号+回号。jgb_source.KINDS の記号)
    coupon = 1.7            # 表面利率(%)。入札前は仮置き
    maturity = 2036-12-20   # 償還日
    issue_date = 2027-01-05 # 発行日(省略可。発行日前の約定の受渡日 = 発行日)

    [[close]]
    code = "JB382"
    date = 2026-12-18       # 引けの日付
    yield = 1.725           # 単利(%)。入札前は仮置きの利率で単価に直す

  書き間違い(知らない項目・日付でない値・同じ銘柄や同じ日の重複・記号の違う銘柄コード)はエラーにする
  (黙って読み飛ばさない)。引け値は [[bond]] に無い銘柄(DBにある銘柄)にも書ける。

■ DBとの合成(lookup)
  - DBにある銘柄は、利率・償還日はDBを正とする。ファイルの値と食い違えば note に出す
    (入札前の仮置きの利率の消し忘れ・銘柄コードの打ち間違いに気づくため)。
  - 発行日はDBに無いので、ファイルに書いてあればDBの銘柄にも使う(LSEGは入札の直後から載り、
    発行日までは受渡日が発行日になるため)。
  - DBにも無くファイルにも無い銘柄は None。
■ 引け値の合成(close)
  DBの引け値と同じく「評価日以前で直近」。DBとファイルのうち日付の新しいほう、同じ日ならDBを使う
  (DBが追いつけばファイルの古い値は自然に使われなくなる)。日付はシートに出るので、古い値なら気づける。

■ 受渡日
  スポットの受渡日 = max(約定日の T+1, 発行日)。発行日前の約定(WI・入札後の発行前取引)は発行日に受け渡す。
"""

import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Dict, NamedTuple, Optional

from engine.common import bond
from engine.common.historical_store import JgbCloseRow
from engine.common.jgb_source import KINDS
from engine.common.paths import LIVE_DATA_DIR

NEW_ISSUES_PATH = LIVE_DATA_DIR / "new_issues.toml"
SPOT_SETTLEMENT_DAYS = 1  # 現物のスポット受渡(T+1)

_KEYS = {"code", "coupon", "maturity", "issue_date"}
_REQUIRED = ("code", "coupon", "maturity")
_CLOSE_KEYS = ("code", "date", "yield")
_SYMBOLS = {symbol for _, symbol in KINDS.values()}
_CODE = re.compile(r"^([A-Z]{2})(\d+)$")


class NewIssue(NamedTuple):
    code: str
    coupon: float  # %
    maturity: date
    issue_date: Optional[date]


class NewIssues(NamedTuple):
    """ファイルの中身。bonds: 銘柄コード → NewIssue、closes: 銘柄コード → {日付: 単利(%)}。"""

    bonds: Dict[str, NewIssue]
    closes: Dict[str, Dict[date, float]]


EMPTY = NewIssues({}, {})


class BondRef(NamedTuple):
    """計算に使う銘柄情報(DBとファイルの合成)。"""

    code: str
    coupon: float  # %
    maturity: date
    issue_date: Optional[date]  # ファイルに書いた発行日(無ければNone)
    in_db: bool  # 銘柄情報がDBのものか(Falseならファイルだけ)
    note: str  # DBとファイルの食い違い等(無ければ空)


def _date(path: Path, code: str, key: str, value) -> date:
    # tomllib は日付を date で返す(日時は datetime になるので受け付けない)
    if type(value) is not date:
        raise ValueError(f"{path}: {code} の {key} は日付で書いてください(例 2036-12-20): {value!r}")
    return value


def _code(path: Path, value) -> str:
    code = str(value or "").strip().upper()
    m = _CODE.match(code)
    if m is None or m.group(1) not in _SYMBOLS:
        symbols = "・".join(sorted(_SYMBOLS))
        raise ValueError(f"{path}: 銘柄コードの形が違います(記号 {symbols} + 回号。例 JB382): {value!r}")
    return f"{m.group(1)}{int(m.group(2))}"


def _number(path: Path, code: str, key: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path}: {code} の {key} は数値(%)で書いてください: {value!r}")
    return float(value)


def _tables(path: Path, raw, key: str) -> list:
    rows = raw.get(key, [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{path}: {key} は [[{key}]] の表で書いてください")
    return rows


def load(path: Optional[Path] = None) -> NewIssues:
    """ファイルの新発債と引け値。ファイルが無ければ空。path の省略時は NEW_ISSUES_PATH。"""
    path = Path(NEW_ISSUES_PATH if path is None else path)
    if not path.is_file():
        return EMPTY
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown_top = sorted(set(raw) - {"bond", "close"})
    if unknown_top:
        raise ValueError(f"{path}: 知らない項目があります: {', '.join(unknown_top)}([[bond]]・[[close]] だけ書けます)")
    return NewIssues(_load_bonds(path, _tables(path, raw, "bond")), _load_closes(path, _tables(path, raw, "close")))


def _load_bonds(path: Path, rows: list) -> Dict[str, NewIssue]:
    out: Dict[str, NewIssue] = {}
    for row in rows:
        missing = [k for k in _REQUIRED if k not in row]
        if missing:
            raise ValueError(f"{path}: [[bond]] に {', '.join(missing)} がありません: {row!r}")
        code = _code(path, row["code"])
        unknown = sorted(set(row) - _KEYS)
        if unknown:
            raise ValueError(f"{path}: {code} に知らない項目があります: {', '.join(unknown)}")
        coupon = _number(path, code, "coupon", row["coupon"])
        maturity = _date(path, code, "maturity", row["maturity"])
        issue = row.get("issue_date")
        issue_date = None if issue is None else _date(path, code, "issue_date", issue)
        if issue_date is not None and issue_date >= maturity:
            raise ValueError(f"{path}: {code} の発行日 {issue_date} が償還日 {maturity} 以降です")
        if code in out:
            raise ValueError(f"{path}: {code} が2回書かれています")
        out[code] = NewIssue(code, coupon, maturity, issue_date)
    return out


def _load_closes(path: Path, rows: list) -> Dict[str, Dict[date, float]]:
    out: Dict[str, Dict[date, float]] = {}
    for row in rows:
        missing = [k for k in _CLOSE_KEYS if k not in row]
        if missing:
            raise ValueError(f"{path}: [[close]] に {', '.join(missing)} がありません: {row!r}")
        code = _code(path, row["code"])
        unknown = sorted(set(row) - set(_CLOSE_KEYS))
        if unknown:
            raise ValueError(f"{path}: {code} の [[close]] に知らない項目があります: {', '.join(unknown)}")
        d = _date(path, code, "date", row["date"])
        by_date = out.setdefault(code, {})
        if d in by_date:
            raise ValueError(f"{path}: {code} の {d} の引け値が2回書かれています")
        by_date[d] = _number(path, code, "yield", row["yield"])
    return out


def _same_coupon(a: float, b: float) -> bool:
    return abs(a - b) < 1e-9


def lookup(store, code: str, issues: Optional[NewIssues] = None) -> Optional[BondRef]:
    """銘柄情報(DBが正、無ければファイル)。どちらにも無ければ None。issues: load() の結果(省略時は読む)。"""
    code = str(code).strip().upper()
    issues = load() if issues is None else issues
    manual = issues.bonds.get(code)
    info = store.jgb_bond(code)
    if info is None:
        if manual is None:
            return None
        return BondRef(code, manual.coupon, manual.maturity, manual.issue_date, False, "")
    note = ""
    if manual is not None and (not _same_coupon(manual.coupon, info.coupon) or manual.maturity != info.maturity):
        note = (
            f"{code}: new_issues.tomlの値(利率{manual.coupon}・償還日{manual.maturity})がDB"
            f"(利率{info.coupon}・償還日{info.maturity})と違います。DBの値を使います"
        )
    return BondRef(code, info.coupon, info.maturity, None if manual is None else manual.issue_date, True, note)


def file_close(issues: NewIssues, code: str, on_or_before: date) -> Optional[JgbCloseRow]:
    """ファイルの、その日以前で直近の引け値。無ければ None。"""
    by_date = issues.closes.get(str(code).strip().upper(), {})
    days = [d for d in by_date if d <= on_or_before]
    if not days:
        return None
    d = max(days)
    return JgbCloseRow(d, by_date[d])


def close(store, code: str, on_or_before: date, issues: Optional[NewIssues] = None) -> Optional[JgbCloseRow]:
    """その日以前で直近の引け値(DBとファイルの新しいほう、同じ日ならDB)。どちらにも無ければ None。"""
    code = str(code).strip().upper()
    issues = load() if issues is None else issues
    db = store.jgb_close(code, on_or_before)
    manual = file_close(issues, code, on_or_before)
    if manual is None or (db is not None and db.as_of_date >= manual.as_of_date):
        return db
    return manual


def spot_settlement(trade_date: date, issue_date: Optional[date]) -> date:
    """スポットの受渡日 = max(T+1, 発行日)。"""
    settle = bond.settlement_date(trade_date, SPOT_SETTLEMENT_DAYS)
    return settle if issue_date is None or issue_date <= settle else issue_date
