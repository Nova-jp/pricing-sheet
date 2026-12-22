"""
ヒストリカル日次カーブのローカルDB(SQLite、data/historical.db)。

朝のバッチ(engine/common/morning_batch.py、手動実行)が historical_data.xlsx(LSEG)から
作成し、日中のヒストリカル系UDFはここを読むだけにする(ブートストラップをしない)。
LSEG由来のデータを含むためコミットしない(*.db は .gitignore 済み)。

■ テーブル
  - quotes  : 日付×テナーの生レート(Midシートの全テナー)。構築方法やテナー選択を
              変えたとき、xlsxの取得期間から外れた過去日もここから作り直せる
  - fixings : TONA実績(Fixingシート)。O/Nのピラーと、過去起算の計算に使う
  - swaption_premiums : TraditionのスワップションATMストラドルのフォワード・プレミアム(bp)とATMのストライク(%)。
              銘柄は「満期x原資産」(例 1Yx10Y)。LSEG(Python API、engine/common/swaption_source.py)から朝バッチが取得する
  - vol_quotes : スワップションATMノーマルvol(営業日ベース、bp/年 = bp/日×√252)。朝バッチが swaption_premiums と
              その日のカーブから計算する(engine/common/option/swaption/convert.py)。分析ブック(PCA・VolHV)が読む。カーブには使わない
  - vol_inputs : vol_quotes を計算した入力(その日のカーブの入力ハッシュとプレミアム)のハッシュ。同じなら計算し直さない
  - swaption_forwards : スワップションの原資産(engine/common/option/swaption/convert.underlying の契約)の、日付×銘柄ごとの
              満期日・起算日・満期日(原資産)・営業日数・Fwd(%)・年金と、同じ契約を前の日付のカーブで評価したFwd
              (forward_prev。最初の日付は NULL)。朝バッチが格子の全銘柄(プレミアムの有無によらない)について
              その日と前の日付のカーブから計算する(engine/common/option/swaption/forward.py)。分析ブック(VolHV・VolLevel)が
              読み、将来はベガのリスクの分解(Fwd→TONAのデルタ)にも使う。IVは vol_quotes と日付・銘柄で突き合わせる
  - swaption_forward_inputs : swaption_forwards を計算した入力(計算方法・その日と前の日付のカーブの入力ハッシュ・
              銘柄)のハッシュ。同じなら計算し直さない
  - curves  : 日付ごとの構築済みカーブ。評価日から暦日1日刻みのDF(GRID_DAYS点)を
              float64の配列でそのまま持つ。構築方法名・入力のハッシュ・使用/不使用テナーも記録
  - asw_quotes : JGBの個別銘柄(bond_code。回号5桁+種別4桁、例 003800067)ごとのASWスプレッド(%、Act/365、PA/SA)。
              朝バッチが curves と jgb_closes から計算する(engine/common/asw.py)。ASWシートが読む。
              カーブのブートストラップには使わない(vol_quotesと同じ位置づけ)
  - asw_inputs : asw_quotes を計算した入力(計算方法・その日のカーブの入力ハッシュ・引け値・銘柄情報)のハッシュ。
              同じなら計算し直さない
  - jgb_bonds : JGBの銘柄情報(銘柄コード JB380 等・RIC・ISIN・利率・償還日)。LSEG(Python API、
              engine/common/jgb_source.py)から朝バッチが取得し、現物オプション(engine.bond_option)が読む
  - jgb_closes : JGBの引け値の単利(日付×銘柄コード)。同じく朝バッチが取得する(配信元はみずほ、
              無い日は大和・JCLで補う。jgb_source.HISTORY_SOURCES)
  - jgb_tenor_yields : 国債の種類ごとの代表年限(2Y=1.75年・5Y=4.25年・10Y=9.25年・20Y=19.25年・30Y=29.25年・
              40Y=37.5年)の複利利回り(%、日付×種類)。新発の枠を外した既発2枠の残存年数での内挿。朝バッチが jgb_bonds・
              jgb_closes から計算する(engine/common/jgb_tenor.py)。PositionSheetのスワップ+国債のPCAが読む
  - jgb_tenor_inputs : jgb_tenor_yields を計算した入力(計算方法・はさんだ銘柄の引け値と銘柄情報)のハッシュ。
              同じなら計算し直さない
  - fut_settles : 長期国債先物の限月ごとの清算値(日付×限月 "2026-12")。朝バッチが
              engine/common/futures_source.py で取得し、ベーシス・つなぎ足(engine/common/jgb_futures.py)が読む
  - fut_invoice : 長期国債先物のインボイススプレッドの材料(日付×限月。清算値・CTDの選択に使ったレポ・CTD・
              先物インプライド複利・フォワードMMS(PA/SA)、%)。朝バッチが curves・fut_settles・jgb_closes・fixings から
              計算する(engine/common/invoice_spread.py)。FutBasisシートとASWPricerの引けの欄が読む
  - fut_invoice_inputs : fut_invoice を計算した入力のハッシュ。同じなら計算し直さない
  - do_spreads : TraditionのDTIBOR vs TONAのスプレッド(DO spread、bp)の引け(日付×DTIBORの期間 1M/3M/6M×テナー)。
              朝バッチが engine/common/do_spread_source.py で取得する(15:00 JST以前の最後のミッド。会社の引けを
              取り込むまでの代わり)。PositionシートのDO moveの基準に使う
  - fetch_coverage : データ(jgb_closes 等)ごとに、LSEGから何日以降を取得済みか(first_date)。朝バッチが
              設定ファイル(settings.toml)の開始日と比べ、足りない過去分だけを取る。銘柄ごとに発行日が違う
              引け値は「DBの最初の日付」では取得済みの範囲が分からないため、取った範囲を記録する
  - batch_runs : 朝バッチの実行の記録(終わった時刻・成否・メッセージ)。各ブックのControlシートの DataStatus が、
              今日の実行があるか・評価日を入れた後に実行したかを、データの日付ではなくこの時刻で判定する
              (engine/common/status_udf.py)

■ なぜ暦日ごとのDFを保存するか(カーブの引き方に依存しないため)
  どんな引き方(Convex Monotone、将来のステップアップ等)で作ったカーブも、
  「日付→DF」に落とせば同じ形式で保存・復元できる。OISの評価はフィキシング日・
  利払日など日付上のDFしか使わないため、全暦日のDFを持てば元のカーブと
  同じパーレートになる(tests/test_historical_store.py で確認)。ピラーと補間方法を
  保存する方式だと、読む側で同じ補間を再現する必要があり引き方に依存してしまう。
  営業日だけでなく暦日で持つのは、祝日カレンダーの違い(QuantLibのバージョン差等)で
  ノードが欠けないようにするため。GRID_DAYSを超える日付は外挿せずエラーにする。

■ 復元
  ql.DiscountCurve(日付, DF) で組み直す(ノード上はDFそのもの)。構築時の評価日には
  依存しないカーブになる。日付の並びはC++側の配列(ql.DateVector)としてプロセス内に
  1本だけ作って使い回し、必要な期間(until)だけ切り出して渡す。Pythonのリストで渡すと
  呼び出しのたびに全要素をC++の配列へ変換し、それが復元時間の大半(約95%)を占めていた。
"""

import json
import sqlite3
from array import array
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Set

import QuantLib as ql

from engine.common.paths import HISTORICAL_DB_PATH

GRID_YEARS = 50  # 最長テナー40Y+フォワード分の余裕
GRID_DAYS = GRID_YEARS * 366
_DF_BYTES = array("d").itemsize

_DDL = """
CREATE TABLE IF NOT EXISTS quotes (
    as_of_date TEXT NOT NULL,
    tenor TEXT NOT NULL,
    rate REAL NOT NULL,
    PRIMARY KEY (as_of_date, tenor)
);
CREATE TABLE IF NOT EXISTS fixings (
    fixing_date TEXT PRIMARY KEY,
    rate REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS vol_quotes (
    as_of_date TEXT NOT NULL,
    label TEXT NOT NULL,
    vol REAL NOT NULL,
    PRIMARY KEY (as_of_date, label)
);
CREATE TABLE IF NOT EXISTS swaption_premiums (
    as_of_date TEXT NOT NULL,
    label TEXT NOT NULL,
    premium REAL NOT NULL,
    atm_strike REAL,
    PRIMARY KEY (as_of_date, label)
);
CREATE TABLE IF NOT EXISTS vol_inputs (
    as_of_date TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS swaption_forwards (
    as_of_date TEXT NOT NULL,
    label TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    days INTEGER NOT NULL,
    forward REAL NOT NULL,
    annuity REAL NOT NULL,
    forward_prev REAL,
    PRIMARY KEY (as_of_date, label)
);
CREATE TABLE IF NOT EXISTS swaption_forward_inputs (
    as_of_date TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS curves (
    as_of_date TEXT PRIMARY KEY,
    builder TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    used_tenors TEXT NOT NULL,
    skipped_tenors TEXT NOT NULL,
    dfs BLOB NOT NULL,
    built_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS asw_quotes (
    as_of_date TEXT NOT NULL,
    bond_code TEXT NOT NULL,
    asw_pa REAL NOT NULL,
    asw_sa REAL NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (as_of_date, bond_code)
);
CREATE INDEX IF NOT EXISTS idx_asw_quotes_bond_code ON asw_quotes(bond_code);
CREATE TABLE IF NOT EXISTS asw_inputs (
    as_of_date TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jgb_bonds (
    code TEXT PRIMARY KEY,
    ric TEXT NOT NULL,
    isin TEXT NOT NULL,
    coupon REAL NOT NULL,
    maturity TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jgb_closes (
    as_of_date TEXT NOT NULL,
    code TEXT NOT NULL,
    simple_yield REAL NOT NULL,
    PRIMARY KEY (as_of_date, code)
);
CREATE TABLE IF NOT EXISTS jgb_tenor_yields (
    as_of_date TEXT NOT NULL,
    kind TEXT NOT NULL,
    tenor REAL NOT NULL,
    compound_yield REAL NOT NULL,
    short_maturity TEXT NOT NULL,
    long_maturity TEXT NOT NULL,
    weight_long REAL NOT NULL,
    PRIMARY KEY (as_of_date, kind)
);
CREATE TABLE IF NOT EXISTS jgb_tenor_inputs (
    as_of_date TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fut_settles (
    as_of_date TEXT NOT NULL,
    contract TEXT NOT NULL,
    settle REAL NOT NULL,
    PRIMARY KEY (as_of_date, contract)
);
CREATE TABLE IF NOT EXISTS fut_invoice (
    as_of_date TEXT NOT NULL,
    contract TEXT NOT NULL,
    futures_price REAL NOT NULL,
    repo REAL NOT NULL,
    ctd TEXT NOT NULL,
    implied_yield REAL NOT NULL,
    mms_pa REAL NOT NULL,
    mms_sa REAL NOT NULL,
    PRIMARY KEY (as_of_date, contract)
);
CREATE TABLE IF NOT EXISTS fut_invoice_inputs (
    as_of_date TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS do_spreads (
    as_of_date TEXT NOT NULL,
    tibor TEXT NOT NULL,
    tenor TEXT NOT NULL,
    spread REAL NOT NULL,
    PRIMARY KEY (as_of_date, tibor, tenor)
);
CREATE TABLE IF NOT EXISTS fetch_coverage (
    dataset TEXT PRIMARY KEY,
    first_date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_runs (
    finished_at TEXT PRIMARY KEY,
    ok INTEGER NOT NULL,
    message TEXT NOT NULL
);
"""


class BatchRun(NamedTuple):
    """batch_runs の1行。finished_at は秒までの文字列(YYYY-MM-DD HH:MM:SS。Excelへはこの文字列のまま渡し、
    日時の浮動小数の丸めで一致の判定がずれないようにする)。"""

    finished_at: str
    ok: bool
    message: str


def batch_stamp(moment: datetime) -> str:
    """batch_runs.finished_at の書式(秒まで)。"""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


class StoredCurve(NamedTuple):
    curve: ql.YieldTermStructureHandle
    index: "ql.OvernightIndex"


class AswRate(NamedTuple):
    pa: float
    sa: float


class SwaptionForwardRow(NamedTuple):
    """swaption_forwards の1行(日付を除く)。"""

    label: str
    expiry_date: date
    start_date: date
    end_date: date
    days: int
    forward: float  # %
    annuity: float  # 想定元本1あたり、年
    forward_prev: Optional[float]  # 同じ契約の前の日付のカーブでのFwd(%)。最初の日付は None


class JgbBondRow(NamedTuple):
    """jgb_bonds の1行(jgb_source.JgbRecord と同じ並び)。"""

    code: str
    ric: str
    isin: str
    coupon: float
    maturity: date


class JgbCloseRow(NamedTuple):
    as_of_date: date
    simple_yield: float


class JgbMasterRow(NamedTuple):
    """銘柄情報と、ある日以前で直近の引け値(無ければ None)。"""

    code: str
    ric: str
    isin: str
    coupon: float
    maturity: date
    close_yield: Optional[float]
    close_date: Optional[date]


def discount_grid(curve: ql.YieldTermStructureHandle, as_of_date: date) -> array:
    """カーブ → 評価日から暦日1日刻みのDF(GRID_DAYS点)。どの引き方のカーブでもよい。"""
    # ブートストラップ系のカーブは評価日に連動して再計算されるため、構築時の評価日に戻す
    ql.Settings.instance().evaluationDate = ql.Date.from_date(as_of_date)
    return array("d", (curve.discount(d) for d in _grid_dates(as_of_date, GRID_DAYS)))


_date_cache = ql.DateVector()  # 連続した暦日(C++側の配列。切り出しもC++内で行われる)
_date_cache_base = 0  # _date_cache[0] のシリアル値
_DATE_CACHE_MARGIN = 10 * 366  # 作り直しの頻度を下げるため前後に余分に確保する


def _grid_dates(start: date, n: int) -> "ql.DateVector":
    global _date_cache, _date_cache_base
    first = ql.Date.from_date(start).serialNumber()
    if first < _date_cache_base or first + n > _date_cache_base + len(_date_cache):
        _date_cache_base = first - _DATE_CACHE_MARGIN
        _date_cache = ql.DateVector(
            [ql.Date(s) for s in range(_date_cache_base, first + GRID_DAYS + _DATE_CACHE_MARGIN)]
        )
    offset = first - _date_cache_base
    return _date_cache[offset:offset + n]


def _iso(d: date) -> str:
    return d.isoformat()


class HistoricalStore:
    def __init__(self, db_path: Path = HISTORICAL_DB_PATH):
        self.db_path = Path(db_path)
        self._session: Optional[sqlite3.Connection] = None

    def exists(self) -> bool:
        return self.db_path.exists()

    def __enter__(self) -> "HistoricalStore":
        """with ブロックの間は接続を1本だけ開いて使い回す(日付ごとに load する
        ヒストリカル計算で、毎回の接続・切断のコストを避けるため)。"""
        self._session = self._open()
        return self

    def __exit__(self, *exc) -> None:
        self._session.close()
        self._session = None

    def _open(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.executescript(_DDL)
        return conn

    @contextmanager
    def _connect(self):
        """接続を必ず閉じる(sqlite3の with 文はコミットするだけで閉じないため、
        Windowsではファイルがロックされたまま残る)。with ブロック中はその接続を使う。"""
        if self._session is not None:
            with self._session:
                yield self._session
            return
        conn = self._open()
        try:
            with conn:  # 正常終了でコミット、例外でロールバック
                yield conn
        finally:
            conn.close()

    # --- バッチ(書き込み) ---

    def save_quotes(self, quotes_by_date: Dict[date, Dict[str, float]]) -> None:
        """日付ごとに丸ごと置き換える(LSEG側の値の修正も反映されるように)。"""
        with self._connect() as conn:
            for as_of_date, quotes in quotes_by_date.items():
                conn.execute("DELETE FROM quotes WHERE as_of_date = ?", (_iso(as_of_date),))
                conn.executemany(
                    "INSERT INTO quotes (as_of_date, tenor, rate) VALUES (?, ?, ?)",
                    [(_iso(as_of_date), tenor, rate) for tenor, rate in quotes.items()],
                )

    def save_fixings(self, fixings: Dict[date, float]) -> None:
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO fixings (fixing_date, rate) VALUES (?, ?) "
                "ON CONFLICT(fixing_date) DO UPDATE SET rate=excluded.rate",
                [(_iso(d), r) for d, r in fixings.items()],
            )

    def save_vol_quotes(self, vols_by_date: Dict[date, Dict[str, float]]) -> None:
        """日付ごとに丸ごと置き換える(save_quotes と同じ)。"""
        with self._connect() as conn:
            for as_of_date, vols in vols_by_date.items():
                conn.execute("DELETE FROM vol_quotes WHERE as_of_date = ?", (_iso(as_of_date),))
                conn.executemany(
                    "INSERT INTO vol_quotes (as_of_date, label, vol) VALUES (?, ?, ?)",
                    [(_iso(as_of_date), label, v) for label, v in vols.items()],
                )

    def save_swaption_premiums(self, rows: Iterable) -> None:
        """swaption_source.PremiumQuote の並び。同じ日付・銘柄は置き換える(LSEG側の修正も反映されるように)。"""
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO swaption_premiums (as_of_date, label, premium, atm_strike) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(as_of_date, label) DO UPDATE SET premium=excluded.premium, atm_strike=excluded.atm_strike",
                [(_iso(r.as_of_date), r.label, r.premium, r.atm_strike) for r in rows],
            )

    def save_do_spreads(self, rows: Iterable) -> None:
        """do_spread_source.DoSpreadQuote の並び。同じ日付・期間・テナーは置き換える。"""
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO do_spreads (as_of_date, tibor, tenor, spread) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(as_of_date, tibor, tenor) DO UPDATE SET spread=excluded.spread",
                [(_iso(r.as_of_date), r.index, r.tenor, r.spread) for r in rows],
            )

    def do_spreads_on(self, as_of_date: date) -> Dict[str, Dict[str, float]]:
        """その日のDO spread {DTIBORの期間(1M/3M/6M): {テナー: bp}}。"""
        result: Dict[str, Dict[str, float]] = {}
        with self._connect() as conn:
            for tibor, tenor, v in conn.execute(
                "SELECT tibor, tenor, spread FROM do_spreads WHERE as_of_date = ?", (_iso(as_of_date),),
            ):
                result.setdefault(tibor, {})[tenor] = v
        return result

    def do_spreads_last_date(self) -> Optional[date]:
        with self._connect() as conn:
            (d,) = conn.execute("SELECT MAX(as_of_date) FROM do_spreads").fetchone()
        return date.fromisoformat(d) if d else None

    def save_vols(self, as_of_date: date, vols: Dict[str, float], input_hash: str) -> None:
        """その日の vol_quotes を丸ごと置き換え、計算した入力のハッシュを記録する。"""
        with self._connect() as conn:
            conn.execute("DELETE FROM vol_quotes WHERE as_of_date = ?", (_iso(as_of_date),))
            conn.executemany(
                "INSERT INTO vol_quotes (as_of_date, label, vol) VALUES (?, ?, ?)",
                [(_iso(as_of_date), label, v) for label, v in vols.items()],
            )
            conn.execute(
                "INSERT INTO vol_inputs (as_of_date, input_hash) VALUES (?, ?) "
                "ON CONFLICT(as_of_date) DO UPDATE SET input_hash=excluded.input_hash",
                (_iso(as_of_date), input_hash),
            )

    def delete_vols_except(self, keep: Iterable[date], until: date) -> int:
        """until 以前で keep 以外の日付の vol_quotes・vol_inputs を消す(プレミアムから計算していない古い行)。
        消した日数を返す。until より後の日付は、プレミアムがまだ無いだけかもしれないので残す。"""
        keep_iso = {_iso(d) for d in keep}
        with self._connect() as conn:
            stale = [d for (d,) in conn.execute(
                "SELECT as_of_date FROM vol_quotes UNION SELECT as_of_date FROM vol_inputs")
                if d not in keep_iso and d <= _iso(until)]
            for d in stale:
                conn.execute("DELETE FROM vol_quotes WHERE as_of_date = ?", (d,))
                conn.execute("DELETE FROM vol_inputs WHERE as_of_date = ?", (d,))
        return len(stale)

    def save_swaption_forwards(
        self, as_of_date: date, rows: Iterable[SwaptionForwardRow], input_hash: str,
    ) -> None:
        """その日の swaption_forwards を丸ごと置き換え、計算した入力のハッシュを記録する。"""
        d = _iso(as_of_date)
        with self._connect() as conn:
            conn.execute("DELETE FROM swaption_forwards WHERE as_of_date = ?", (d,))
            conn.executemany(
                "INSERT INTO swaption_forwards (as_of_date, label, expiry_date, start_date, end_date, days, forward, "
                "annuity, forward_prev) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(d, r.label, _iso(r.expiry_date), _iso(r.start_date), _iso(r.end_date), r.days, r.forward,
                  r.annuity, r.forward_prev) for r in rows],
            )
            conn.execute(
                "INSERT INTO swaption_forward_inputs (as_of_date, input_hash) VALUES (?, ?) "
                "ON CONFLICT(as_of_date) DO UPDATE SET input_hash=excluded.input_hash",
                (d, input_hash),
            )

    def delete_swaption_forwards_except(self, keep: Iterable[date]) -> int:
        """keep 以外の日付(カーブが無くなった日)の swaption_forwards・swaption_forward_inputs を消す。消した日数を返す。"""
        keep_iso = {_iso(d) for d in keep}
        with self._connect() as conn:
            stale = [d for (d,) in conn.execute(
                "SELECT as_of_date FROM swaption_forwards UNION SELECT as_of_date FROM swaption_forward_inputs")
                if d not in keep_iso]
            for d in stale:
                conn.execute("DELETE FROM swaption_forwards WHERE as_of_date = ?", (d,))
                conn.execute("DELETE FROM swaption_forward_inputs WHERE as_of_date = ?", (d,))
        return len(stale)

    def save_curve(
        self, as_of_date: date, builder: str, input_hash: str,
        used_tenors: Iterable[str], skipped_tenors: Iterable[str], dfs: array,
    ) -> None:
        if len(dfs) != GRID_DAYS:
            raise ValueError(f"DFの点数が不正です: {len(dfs)} (期待 {GRID_DAYS})")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO curves VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(as_of_date) DO UPDATE SET "
                "builder=excluded.builder, input_hash=excluded.input_hash, "
                "used_tenors=excluded.used_tenors, skipped_tenors=excluded.skipped_tenors, "
                "dfs=excluded.dfs, built_at=excluded.built_at",
                (
                    _iso(as_of_date), builder, input_hash, json.dumps(list(used_tenors)),
                    json.dumps(list(skipped_tenors)), dfs.tobytes(),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def save_asw_day(self, as_of_date: date, rates: Dict[str, "AswRate"], input_hash: str) -> None:
        """その日の asw_quotes を丸ごと置き換え({bond_code: AswRate})、計算した入力のハッシュを記録する。"""
        d = _iso(as_of_date)
        stamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute("DELETE FROM asw_quotes WHERE as_of_date = ?", (d,))
            conn.executemany(
                "INSERT INTO asw_quotes (as_of_date, bond_code, asw_pa, asw_sa, updated_at) VALUES (?, ?, ?, ?, ?)",
                [(d, code, r.pa, r.sa, stamp) for code, r in rates.items()],
            )
            conn.execute(
                "INSERT INTO asw_inputs (as_of_date, input_hash) VALUES (?, ?) "
                "ON CONFLICT(as_of_date) DO UPDATE SET input_hash=excluded.input_hash",
                (d, input_hash),
            )

    def delete_asw_except(self, keep: Iterable[date]) -> int:
        """keep 以外の日付(計算していない日。以前Neonから取得した値を含む)の asw_quotes・asw_inputs を消す。
        消した日数を返す。"""
        keep_iso = {_iso(d) for d in keep}
        with self._connect() as conn:
            stale = [d for (d,) in conn.execute(
                "SELECT DISTINCT as_of_date FROM asw_quotes UNION SELECT as_of_date FROM asw_inputs")
                if d not in keep_iso]
            for d in stale:
                conn.execute("DELETE FROM asw_quotes WHERE as_of_date = ?", (d,))
                conn.execute("DELETE FROM asw_inputs WHERE as_of_date = ?", (d,))
        return len(stale)

    def save_jgb_tenor_day(self, as_of_date: date, rows: Iterable, input_hash: str) -> None:
        """その日の jgb_tenor_yields を丸ごと置き換え(rows: jgb_tenor.TenorYield)、計算した入力のハッシュを記録する。"""
        d = _iso(as_of_date)
        with self._connect() as conn:
            conn.execute("DELETE FROM jgb_tenor_yields WHERE as_of_date = ?", (d,))
            conn.executemany(
                "INSERT INTO jgb_tenor_yields (as_of_date, kind, tenor, compound_yield, short_maturity, "
                "long_maturity, weight_long) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(d, r.kind, r.tenor, r.value, _iso(r.short), _iso(r.long), r.weight_long) for r in rows],
            )
            conn.execute(
                "INSERT INTO jgb_tenor_inputs (as_of_date, input_hash) VALUES (?, ?) "
                "ON CONFLICT(as_of_date) DO UPDATE SET input_hash=excluded.input_hash",
                (d, input_hash),
            )

    def delete_jgb_tenor_except(self, keep: Iterable[date]) -> int:
        """keep 以外の日付の jgb_tenor_yields・jgb_tenor_inputs を消す。消した日数を返す。"""
        keep_iso = {_iso(d) for d in keep}
        with self._connect() as conn:
            stale = [d for (d,) in conn.execute(
                "SELECT DISTINCT as_of_date FROM jgb_tenor_yields UNION SELECT as_of_date FROM jgb_tenor_inputs")
                if d not in keep_iso]
            for d in stale:
                conn.execute("DELETE FROM jgb_tenor_yields WHERE as_of_date = ?", (d,))
                conn.execute("DELETE FROM jgb_tenor_inputs WHERE as_of_date = ?", (d,))
        return len(stale)

    def jgb_tenor_input_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM jgb_tenor_inputs").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def jgb_tenor_yields(self) -> Dict[date, Dict[str, float]]:
        """{日付: {種類(2Y等): 代表年限の複利(%)}}。"""
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, kind, y in conn.execute("SELECT as_of_date, kind, compound_yield FROM jgb_tenor_yields"):
                result.setdefault(date.fromisoformat(d), {})[kind] = y
        return result

    def jgb_closes_all(self) -> Dict[date, Dict[str, float]]:
        """全期間の引け値の単利 {日付: {銘柄コード: 単利}}。"""
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, code, y in conn.execute("SELECT as_of_date, code, simple_yield FROM jgb_closes"):
                result.setdefault(date.fromisoformat(d), {})[code] = y
        return result

    def save_fut_invoice_day(self, as_of_date: date, rows: Iterable, input_hash: str) -> None:
        """その日の fut_invoice を丸ごと置き換え(invoice_spread.InvoiceDay の並び)、計算した入力のハッシュを記録する。"""
        d = _iso(as_of_date)
        with self._connect() as conn:
            conn.execute("DELETE FROM fut_invoice WHERE as_of_date = ?", (d,))
            conn.executemany(
                "INSERT INTO fut_invoice (as_of_date, contract, futures_price, repo, ctd, implied_yield, mms_pa, mms_sa) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(d, *r) for r in rows],
            )
            conn.execute(
                "INSERT INTO fut_invoice_inputs (as_of_date, input_hash) VALUES (?, ?) "
                "ON CONFLICT(as_of_date) DO UPDATE SET input_hash=excluded.input_hash",
                (d, input_hash),
            )

    def delete_fut_invoice_except(self, keep: Iterable[date]) -> int:
        """keep 以外の日付(計算していない日)の fut_invoice・fut_invoice_inputs を消す。消した日数を返す。"""
        keep_iso = {_iso(d) for d in keep}
        with self._connect() as conn:
            stale = [d for (d,) in conn.execute(
                "SELECT DISTINCT as_of_date FROM fut_invoice UNION SELECT as_of_date FROM fut_invoice_inputs")
                if d not in keep_iso]
            for d in stale:
                conn.execute("DELETE FROM fut_invoice WHERE as_of_date = ?", (d,))
                conn.execute("DELETE FROM fut_invoice_inputs WHERE as_of_date = ?", (d,))
        return len(stale)

    def save_jgb_bonds(self, rows: Iterable) -> None:
        """銘柄情報をupsertする(償還済みで一覧から消えた銘柄も残す。過去日の計算に使うため)。"""
        stamp = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO jgb_bonds (code, ric, isin, coupon, maturity, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(code) DO UPDATE SET ric=excluded.ric, "
                "isin=excluded.isin, coupon=excluded.coupon, maturity=excluded.maturity, "
                "updated_at=excluded.updated_at",
                [(r.code, r.ric, r.isin, r.coupon, _iso(r.maturity), stamp) for r in rows],
            )

    def save_jgb_closes(self, rows: Iterable) -> None:
        """引け値(as_of_date, code, simple_yield)をupsertする(同じ日・銘柄は上書き)。"""
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO jgb_closes (as_of_date, code, simple_yield) VALUES (?, ?, ?) "
                "ON CONFLICT(as_of_date, code) DO UPDATE SET simple_yield=excluded.simple_yield",
                [(_iso(r.as_of_date), r.code, r.simple_yield) for r in rows],
            )

    def save_fut_settles(self, rows: Iterable) -> None:
        """先物の清算値(as_of_date, contract "2026-12", settle)をupsertする。"""
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO fut_settles (as_of_date, contract, settle) VALUES (?, ?, ?) "
                "ON CONFLICT(as_of_date, contract) DO UPDATE SET settle=excluded.settle",
                [(_iso(d), contract, settle) for d, contract, settle in rows],
            )

    # --- 読み込み ---

    def jgb_bond(self, code: str) -> Optional[JgbBondRow]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT code, ric, isin, coupon, maturity FROM jgb_bonds WHERE code = ?", (code,),
            ).fetchone()
        if row is None:
            return None
        return JgbBondRow(row[0], row[1], row[2], row[3], date.fromisoformat(row[4]))

    def jgb_close(self, code: str, on_or_before: date) -> Optional[JgbCloseRow]:
        """その日以前で直近の引け値。無ければ None。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT as_of_date, simple_yield FROM jgb_closes WHERE code = ? AND as_of_date <= ? "
                "ORDER BY as_of_date DESC LIMIT 1",
                (code, _iso(on_or_before)),
            ).fetchone()
        return None if row is None else JgbCloseRow(date.fromisoformat(row[0]), row[1])

    def jgb_master(self, on_or_before: date) -> List[JgbMasterRow]:
        """全銘柄(償還日・銘柄コードの順)と、それぞれのその日以前で直近の引け値。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT b.code, b.ric, b.isin, b.coupon, b.maturity, c.simple_yield, c.as_of_date "
                "FROM jgb_bonds b LEFT JOIN jgb_closes c ON c.code = b.code AND c.as_of_date = "
                "(SELECT MAX(as_of_date) FROM jgb_closes WHERE code = b.code AND as_of_date <= ?) "
                "ORDER BY b.maturity, b.code",
                (_iso(on_or_before),),
            ).fetchall()
        return [
            JgbMasterRow(
                r[0], r[1], r[2], r[3], date.fromisoformat(r[4]), r[5],
                None if r[6] is None else date.fromisoformat(r[6]),
            )
            for r in rows
        ]

    def jgb_closes_between(self, start: date, end: date, prefix: str = "") -> Dict[date, Dict[str, float]]:
        """start〜end の引け値の単利を {日付: {銘柄コード: 単利}} で(prefix で銘柄を絞る。例 "JB")。"""
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, code, y in conn.execute(
                "SELECT as_of_date, code, simple_yield FROM jgb_closes "
                "WHERE as_of_date BETWEEN ? AND ? AND code LIKE ?",
                (_iso(start), _iso(end), f"{prefix}%"),
            ):
                result.setdefault(date.fromisoformat(d), {})[code] = y
        return result

    def fut_settles(self) -> Dict[str, Dict[date, float]]:
        """{限月 "2026-12": {日付: 清算値}}。"""
        result: Dict[str, Dict[date, float]] = {}
        with self._connect() as conn:
            for d, contract, settle in conn.execute("SELECT as_of_date, contract, settle FROM fut_settles"):
                result.setdefault(contract, {})[date.fromisoformat(d)] = settle
        return result

    def fut_last_dates(self) -> Dict[str, date]:
        """限月ごとの保存済みの最終日(差分取得の起点)。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT contract, MAX(as_of_date) FROM fut_settles GROUP BY contract").fetchall()
        return {c: date.fromisoformat(d) for c, d in rows}

    def fut_invoice(self, until: Optional[date] = None) -> Dict[str, Dict[date, tuple]]:
        """{限月 "2026-12": {日付: (清算値, レポ, CTD, 先物インプライド複利, MMS PA, MMS SA)}}(until 以前)。"""
        query = "SELECT as_of_date, contract, futures_price, repo, ctd, implied_yield, mms_pa, mms_sa FROM fut_invoice"
        params: list = []
        if until is not None:
            query += " WHERE as_of_date <= ?"
            params.append(_iso(until))
        result: Dict[str, Dict[date, tuple]] = {}
        with self._connect() as conn:
            for d, contract, *values in conn.execute(query, params):
                result.setdefault(contract, {})[date.fromisoformat(d)] = tuple(values)
        return result

    def fut_invoice_input_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM fut_invoice_inputs").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def asw_quotes(self) -> Dict[date, Dict[str, "AswRate"]]:
        """{日付: {bond_code: AswRate(pa, sa)}}。"""
        result: Dict[date, Dict[str, AswRate]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT as_of_date, bond_code, asw_pa, asw_sa FROM asw_quotes"
            ).fetchall()
        for d, bond_code, pa, sa in rows:
            result.setdefault(date.fromisoformat(d), {})[bond_code] = AswRate(pa, sa)
        return result

    def asw_quotes_for(
        self, bond_code: str, from_date: Optional[date] = None, to_date: Optional[date] = None,
    ) -> Dict[date, "AswRate"]:
        """1銘柄分の{日付: AswRate(pa, sa)}。from_date/to_dateで絞れる(省略時はその方向は無制限)。
        asw_quotes()(全銘柄・全期間)よりこちらを使う(ASWヒストリカルチャートUDF用、
        全件を毎回メモリに展開しない)。"""
        query = "SELECT as_of_date, asw_pa, asw_sa FROM asw_quotes WHERE bond_code = ?"
        params: list = [bond_code]
        if from_date is not None:
            query += " AND as_of_date >= ?"
            params.append(_iso(from_date))
        if to_date is not None:
            query += " AND as_of_date <= ?"
            params.append(_iso(to_date))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return {date.fromisoformat(d): AswRate(pa, sa) for d, pa, sa in rows}

    def quotes(self) -> Dict[date, Dict[str, float]]:
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, tenor, rate in conn.execute("SELECT as_of_date, tenor, rate FROM quotes"):
                result.setdefault(date.fromisoformat(d), {})[tenor] = rate
        return result

    def quotes_on(self, as_of_date: date) -> Dict[str, float]:
        """その日の生レート {テナー: %}(Midシートの表記)。無ければ空。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tenor, rate FROM quotes WHERE as_of_date = ?", (_iso(as_of_date),),
            ).fetchall()
        return dict(rows)

    def quotes_last_date(self, on_or_before: date) -> Optional[date]:
        """生レート(quotes)がある、その日以前で最後の日付。無ければ None。"""
        with self._connect() as conn:
            (d,) = conn.execute(
                "SELECT MAX(as_of_date) FROM quotes WHERE as_of_date <= ?", (_iso(on_or_before),),
            ).fetchone()
        return date.fromisoformat(d) if d else None

    def vol_quotes(self) -> Dict[date, Dict[str, float]]:
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, label, v in conn.execute("SELECT as_of_date, label, vol FROM vol_quotes"):
                result.setdefault(date.fromisoformat(d), {})[label] = v
        return result

    def swaption_premiums(self) -> Dict[date, Dict[str, float]]:
        """{日付: {満期x原資産: プレミアム(bp)}}。"""
        result: Dict[date, Dict[str, float]] = {}
        with self._connect() as conn:
            for d, label, p in conn.execute("SELECT as_of_date, label, premium FROM swaption_premiums"):
                result.setdefault(date.fromisoformat(d), {})[label] = p
        return result

    def swaption_premium_labels(self) -> set:
        """保存済みのプレミアムの銘柄(「満期x原資産」)。"""
        with self._connect() as conn:
            return {label for (label,) in conn.execute("SELECT DISTINCT label FROM swaption_premiums")}

    def jgb_closes_last_date(self, on_or_before: Optional[date] = None) -> Optional[date]:
        """引け値がある最後の日付(on_or_before を渡せばその日以前で)。"""
        with self._connect() as conn:
            (d,) = conn.execute(
                "SELECT MAX(as_of_date) FROM jgb_closes WHERE as_of_date <= ?",
                (_iso(on_or_before or date.max),),
            ).fetchone()
        return date.fromisoformat(d) if d else None

    def fetch_coverage(self, dataset: str) -> Optional[date]:
        """dataset をLSEGから何日以降取得済みか(記録が無ければ None)。"""
        with self._connect() as conn:
            row = conn.execute("SELECT first_date FROM fetch_coverage WHERE dataset = ?", (dataset,)).fetchone()
        return date.fromisoformat(row[0]) if row else None

    def set_fetch_coverage(self, dataset: str, first_date: date) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO fetch_coverage (dataset, first_date) VALUES (?, ?) "
                "ON CONFLICT(dataset) DO UPDATE SET first_date=excluded.first_date",
                (dataset, _iso(first_date)),
            )

    def record_batch_run(self, finished_at: datetime, ok: bool, message: str = "") -> BatchRun:
        """朝バッチの実行を記録する(終わったときに1回。失敗も記録する)。"""
        run = BatchRun(batch_stamp(finished_at), bool(ok), message)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO batch_runs (finished_at, ok, message) VALUES (?, ?, ?) "
                "ON CONFLICT(finished_at) DO UPDATE SET ok=excluded.ok, message=excluded.message",
                (run.finished_at, int(run.ok), run.message),
            )
        return run

    def last_batch_run(self) -> Optional[BatchRun]:
        """最後の朝バッチの実行(記録が無ければ None)。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT finished_at, ok, message FROM batch_runs ORDER BY finished_at DESC LIMIT 1"
            ).fetchone()
        return BatchRun(row[0], bool(row[1]), row[2]) if row else None

    def swaption_premiums_first_date(self) -> Optional[date]:
        with self._connect() as conn:
            (d,) = conn.execute("SELECT MIN(as_of_date) FROM swaption_premiums").fetchone()
        return date.fromisoformat(d) if d else None

    def swaption_premiums_last_date(self) -> Optional[date]:
        with self._connect() as conn:
            (d,) = conn.execute("SELECT MAX(as_of_date) FROM swaption_premiums").fetchone()
        return date.fromisoformat(d) if d else None

    def asw_input_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM asw_inputs").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def vol_input_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM vol_inputs").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def swaption_forward_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM swaption_forward_inputs").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def swaption_forwards(self, labels: Iterable[str]) -> Dict[date, Dict[str, SwaptionForwardRow]]:
        """{日付: {銘柄: 行}}(labels の銘柄だけ。表記はDBのまま「1Yx10Y」)。"""
        names = list(dict.fromkeys(labels))
        if not names:
            return {}
        result: Dict[date, Dict[str, SwaptionForwardRow]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT as_of_date, label, expiry_date, start_date, end_date, days, forward, annuity, forward_prev "
                f"FROM swaption_forwards WHERE label IN ({','.join('?' * len(names))})",
                names,
            ).fetchall()
        for d, label, e, s, m, days, fwd, ann, prev in rows:
            result.setdefault(date.fromisoformat(d), {})[label] = SwaptionForwardRow(
                label, date.fromisoformat(e), date.fromisoformat(s), date.fromisoformat(m), days, fwd, ann, prev,
            )
        return result

    def fixings(self) -> Dict[date, float]:
        with self._connect() as conn:
            rows = conn.execute("SELECT fixing_date, rate FROM fixings").fetchall()
        return {date.fromisoformat(d): r for d, r in rows}

    def input_hashes(self) -> Dict[date, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, input_hash FROM curves").fetchall()
        return {date.fromisoformat(d): h for d, h in rows}

    def used_tenors(self) -> Dict[date, Set[str]]:
        """日付ごとにカーブの構築に使ったテナー(curve.normalize_tenor の表記)。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date, used_tenors FROM curves").fetchall()
        return {date.fromisoformat(d): set(json.loads(t)) for d, t in rows}

    def dates(self) -> List[date]:
        """カーブが保存されている日付(昇順)。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT as_of_date FROM curves ORDER BY as_of_date").fetchall()
        return [date.fromisoformat(r[0]) for r in rows]

    def load(self, as_of_date: date, until: Optional[date] = None) -> StoredCurve:
        """保存済みカーブを ql.DiscountCurve として復元する。

        until: この日付までのDFだけを読む(短いスワップの計算を速くするため)。
        省略時は保存範囲の全体。範囲外の日付を評価に使うとQuantLibがエラーにする。
        """
        n = GRID_DAYS if until is None else (until - as_of_date).days + 1
        if n > GRID_DAYS:
            raise ValueError(
                f"{as_of_date}のカーブの保存範囲({GRID_YEARS}年)を超える日付です: {until}"
            )
        n = max(n, 2)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT substr(dfs, 1, ?) FROM curves WHERE as_of_date = ?",
                (n * _DF_BYTES, _iso(as_of_date)),
            ).fetchone()
        if row is None:
            raise ValueError(f"{as_of_date}のカーブがDBにありません")
        dfs = array("d")
        dfs.frombytes(row[0])
        curve = ql.DiscountCurve(_grid_dates(as_of_date, n), dfs.tolist(), ql.Actual365Fixed())
        handle = ql.YieldTermStructureHandle(curve)
        return StoredCurve(curve=handle, index=ql.Tonar(handle))
