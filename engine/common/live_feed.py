"""
リアルタイムのフィード(常駐プロセス)。LSEG Workspaceのデスクトップセッションで live_feed.toml の
RICを購読し続け、最新の値を data/live.db(engine/common/live_store.py)に書く。

    python -m engine.common.live_feed            # リポジトリ直下で起動。Ctrl+Cで止める
    python -m engine.common.live_feed --config 別の設定.toml

■ 流れ
  - 起動するとLSEGのセッションを開き、データセット("swap"・"vol")ごとに購読を開く。
    ティック(refresh/update)はメモリ上の最新値に反映するだけ
  - 値が変わったデータセットは最大 write_interval_sec ごとに、ブックが読む形の行にして書く
    (LiveStore.publish。値が同じなら書かない)
  - ティックの有無に関係なく heartbeat_sec ごとに、データセットごとの状態(ハートビート)を書く。
    ブックの LiveQuotes はハートビートが stale_after_sec より古いか状態が ok でなければエラーにする
  - 接続が切れたらまずライブラリ自身の再接続を待ち、resubscribe_after_sec たっても戻らなければ
    セッションと購読を開き直す
  - 終了時(Ctrl+C)は状態を stopped にして書く(ブックはすぐに「停止しています」と分かる)

■ 行の形(ブック側は変えない。以前の LiveFeed.xlsm の PublishLive と同じ)
  - kind="ois": [Ticker, BIDとASKのミッド, 起算日, 満期日]。起算日・満期日はTraditionの GV1_DATE/GV2_DATE、
    東短(Totan ICAP)の START_DT/MATUR_DATE のどちらか(ブローカーで入る欄が違う)。RICが空欄の行
    (そのブローカーにクオートが無いテナー)は購読せず、値を空欄にする
  - kind="vol": [銘柄, RIC, 営業日ベースのノーマルvol(bp/年), プレミアム(bp、購読した PRIMACT_1 のまま)]。
    volは3列目(読む側は列の位置で読む。最後の列ではない)。プレミアムは確認・表示用(BondOptionの行列)
    同じ時に、名前に "_stdev" を付けたデータセット(例 "vol_stdev")に [銘柄, RIC, 満期までの標準偏差 σ√T(bp),
    プレミアム] を書く(行の形は同じで、3列目だけが違う)。σ√T は満期までの残りの数え方に依らないので、ブックが
    自分の数え方(TimeDecay)の日数で割ってvolに直す(engine/common/option/term.py)。状態(ハートビート)は元の
    データセットと同じ。列を足さずに別の名前にしたのは、"vol" を読むシートでスピルの右隣が埋まっているため
  - kind="fut": [Ticker, BID, ASK, 直近の約定(CF_LAST), 受渡日(DELIV_DATE)]。長期国債先物のつなぎ足(JGBc1・JGBc2)。
    片側だけの気配もそのまま書く(ミッドか約定のどちらを使うかはブックの式)。受渡日はブックで限月の答え合わせに使う
  - kind="jgb": [Ticker, 単利のミッド(%), 銘柄コード, 償還日, クーポン(%)]。現物国債のカレント(LSEGのベンチマーク
    JP{n}YT=RR。中身はTradewebのコンポジットでBBではない)。単利は RT_YIELD_1(BID側)と SEC_YLD_1(ASK側)のミッド
    (BID/ASK のフィールドは複利なので使わない)。銘柄コード(JB385等)は中身の銘柄のRIC(BKGD_REF)から作る
    (新発でカレントが替わると変わる)。引けからの変化(スライド)は、ブックがDBの引け値(正)との差で出す。値は大体の動きを見る用
  銘柄の状態が異常(Suspect・存在しない等)か、BID・ASKのどちらかが無ければ値を空欄にする
  (黙って古い値・片側の値を使わない)。

■ ボラ(kind="vol")はプレミアムから計算して書く
  購読するのはTraditionのATMストラドルのフォワード・プレミアム(JPY{満期}{原資産}TOATM=TRDT の PRIMACT_1)。
  書くたびに、curve で指定した kind="ois" のデータセットのライブのレートでカーブを組み
  (テナー・構築方法は historical_curve.toml = 日次カーブDBと同じ)、engine/common/option/swaption/convert.py で
  営業日ベースのvolに換え、元のプレミアムも行に残す(満期までの残りは書く時刻で数える。engine/common/option/term.py)。どちらかの値が
  変われば計算し直し、変わらなくても vol_refresh_sec ごとに計算し直す(日中の残りが減っていくため)。
  カーブを組めなければvolを空欄にし(プレミアムは残す)、状態のメッセージに理由を出す。QuantLibの計算はこのプロセスの
  メインのスレッドだけで行う(UDFサーバと取り合わない)。

LSEGのライブラリ(lseg.data)は起動時にだけ読み込む(テストはLSEG無しで動くように、接続部分を差し替える)。
"""

import argparse
import logging
import os
import threading
import time
import tomllib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from engine.common.jgb_source import code_from_ric
from engine.common.live_store import FEED_OK, FEED_STOPPED, FeedStatus, LiveStore
from engine.common.paths import LIVE_DATA_DIR, REPO_ROOT
from engine.common.swaption_source import in_grid as swaption_in_grid, ric as swaption_ric

DEFAULT_CONFIG = REPO_ROOT / "live_feed.toml"
STDEV_SUFFIX = "_stdev"  # kind="vol" のデータセットの σ√T を書くデータセットの名前の後ろ
CURVE_CONFIG = REPO_ROOT / "historical_curve.toml"  # ボラの計算に使うカーブのテナー・構築方法
LOG_PATH = LIVE_DATA_DIR / "live_feed.log"  # live.dbと同じ場所(メインの作業ツリー)

# データセットの種類 → 購読するフィールド
KIND_FIELDS: Dict[str, Tuple[str, ...]] = {
    "ois": ("BID", "ASK", "GV1_DATE", "GV2_DATE", "START_DT", "MATUR_DATE"),
    "vol": ("PRIMACT_1",),  # ATMストラドルのフォワード・プレミアム(bp)。CF_LASTと同じ値
    "fut": ("BID", "ASK", "CF_LAST", "DELIV_DATE"),  # 長期国債先物(気配・約定は単価、受渡日)
    # 現物国債のカレント: 単利のBID・ASK、中身の銘柄のRIC、償還日、クーポン(BID/ASKは複利なので使わない)
    "jgb": ("RT_YIELD_1", "SEC_YLD_1", "BKGD_REF", "MATUR_DATE", "COUPN_RATE"),
}

CONNECTING = "connecting"  # 起動直後・開き直している途中
RECONNECTING = "reconnecting"  # 接続が切れた(ライブラリの再接続待ち・開き直し待ち)
SUSPECT = "suspect"  # 接続はあるが、そのデータセットの全銘柄が異常

log = logging.getLogger("live_feed")


# ── 設定(live_feed.toml) ───────────────────────────────────────────────────

@dataclass(frozen=True)
class Timing:
    write_interval_sec: float = 1.0
    heartbeat_sec: float = 2.0
    stale_after_sec: float = 10.0
    resubscribe_after_sec: float = 30.0
    vol_refresh_sec: float = 60.0  # ボラは値が変わらなくてもこの間隔で計算し直す(満期までの日中の残りが減るため)


@dataclass(frozen=True)
class Dataset:
    name: str
    kind: str
    rows: Tuple[Tuple[str, str], ...]  # (ブックで引き当てる表記, RIC)。kind="ois"はRICが空欄でもよい
    curve: Optional[str] = None  # kind="vol": カーブを組む kind="ois" のデータセットの名前

    @property
    def fields(self) -> Tuple[str, ...]:
        return KIND_FIELDS[self.kind]

    @property
    def rics(self) -> List[str]:
        return [ric for _, ric in self.rows if ric]


@dataclass(frozen=True)
class FeedConfig:
    timing: Timing
    datasets: Tuple[Dataset, ...]


def load_config(path: Path = DEFAULT_CONFIG) -> FeedConfig:
    """live_feed.toml を読み、誤りがあれば ValueError(起動時に止める)。項目が無ければ既定値。"""
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return parse_config(raw)


def parse_config(raw: dict) -> FeedConfig:
    timing_raw = dict(raw.get("timing", {}))
    unknown = set(timing_raw) - set(Timing.__dataclass_fields__)
    if unknown:
        raise ValueError(f"[timing] に知らない項目があります: {sorted(unknown)}")
    try:
        timing = Timing(**{k: float(v) for k, v in timing_raw.items()})
    except (TypeError, ValueError):
        raise ValueError(f"[timing] の値は秒数(数値)にしてください: {timing_raw}") from None
    for name, value in vars(timing).items():
        if value <= 0:
            raise ValueError(f"[timing] {name} は正の秒数にしてください: {value}")
    if timing.stale_after_sec < 2 * timing.heartbeat_sec:
        raise ValueError(
            f"[timing] stale_after_sec({timing.stale_after_sec:g})は heartbeat_sec({timing.heartbeat_sec:g})の"
            "2倍以上にしてください(ハートビートが1回遅れただけで停止と判定されるため)"
        )
    if timing.write_interval_sec >= timing.stale_after_sec:
        raise ValueError("[timing] write_interval_sec は stale_after_sec より短くしてください")

    datasets = [_parse_dataset(d) for d in raw.get("datasets", [])]
    if not datasets:
        raise ValueError("[[datasets]] がありません")
    names = [d.name for d in datasets]
    if len(set(names)) != len(names):
        raise ValueError(f"datasets の name が重複しています: {names}")
    for d in datasets:
        if d.kind == "vol" and stdev_dataset(d.name) in names:
            raise ValueError(f"datasets の name {stdev_dataset(d.name)!r} は {d.name!r}(vol)の σ√T に使うので付けられません")
    kinds = {d.name: d.kind for d in datasets}
    for d in datasets:
        if d.kind == "vol" and kinds.get(d.curve) != "ois":
            raise ValueError(
                f'datasets {d.name!r}(vol)の curve には kind="ois" のデータセットの name を書いてください: {d.curve!r}'
            )
    return FeedConfig(timing, tuple(datasets))


def stdev_dataset(name: str) -> str:
    """kind="vol" のデータセット name の σ√T を書くデータセットの名前(例 "vol" → "vol_stdev")。"""
    return f"{name}{STDEV_SUFFIX}"


def _parse_dataset(raw: dict) -> Dataset:
    name = str(raw.get("name", "")).strip().lower()
    kind = str(raw.get("kind", "")).strip().lower()
    if not name:
        raise ValueError(f"datasets に name がありません: {raw}")
    if kind not in KIND_FIELDS:
        raise ValueError(f"datasets {name!r} の kind は {sorted(KIND_FIELDS)} のどれかにしてください: {kind!r}")
    if kind == "vol":
        expiries, tenors = raw.get("expiries", []), raw.get("tenors", [])
        if not expiries or not tenors:
            raise ValueError(f"datasets {name!r}(vol)には expiries と tenors を並べてください")
        # 満期+原資産が40年を超える銘柄は除く(朝バッチの格子と同じ規則。swaption_source.in_grid)
        rows = [(f"{e}x{t}", swaption_ric(e, t)) for e in expiries for t in tenors if swaption_in_grid(e, t)]
    else:
        rows = raw.get("rows", [])
        if not rows or any(not isinstance(r, list) or len(r) != 2 for r in rows):
            raise ValueError(f'datasets {name!r} の rows は ["Ticker", "RIC"] の並びにしてください')
        # RICの空欄 = そのブローカーにクオートが無いテナー(行は残し、値を空欄にする)
        rows = [(str(label).strip(), str(ric).strip()) for label, ric in rows]
        if not any(ric for _, ric in rows):
            raise ValueError(f"datasets {name!r} のRICが全部空です")
    for i, (label, ric) in enumerate(rows):
        if not label.strip():
            raise ValueError(f"datasets {name!r} の{i + 1}行目のTickerが空です")
    for what, values in (("Ticker", [r[0] for r in rows]), ("RIC", [r[1] for r in rows if r[1]])):
        dup = sorted({v for v in values if values.count(v) > 1})
        if dup:
            raise ValueError(f"datasets {name!r} で{what}が重複しています: {dup}")
    curve = (str(raw.get("curve", "")).strip().lower() or None) if kind == "vol" else None
    return Dataset(name, kind, tuple(rows), curve)


# ── データセットごとの受信状態 ───────────────────────────────────────────────

class DatasetFeed:
    """1つのデータセットの最新値と銘柄ごとの状態。LSEGのコールバック(別スレッド)から更新される。"""

    def __init__(self, dataset: Dataset):
        self.dataset = dataset
        self._lock = threading.Lock()
        self._fields: Dict[str, dict] = {}
        self._bad: Dict[str, str] = {}  # RIC → 異常の内容
        self._dirty = True
        self.last_tick_at: Optional[datetime] = None

    def on_refresh(self, fields, ric, stream=None, now: Optional[datetime] = None) -> None:
        """銘柄の全フィールド(購読の開始・回復時)。"""
        with self._lock:
            self._fields[ric] = dict(fields or {})
            self._bad.pop(ric, None)
            self._tick(now)

    def on_update(self, fields, ric, stream=None, now: Optional[datetime] = None) -> None:
        """変わったフィールドだけ。"""
        with self._lock:
            self._fields.setdefault(ric, {}).update(fields or {})
            self._tick(now)

    def on_status(self, status, ric, stream=None, now: Optional[datetime] = None) -> None:
        """銘柄の状態。Stream=Open かつ Data=Ok 以外は異常として値を空欄にする。"""
        state = (status or {}).get("State", status or {})
        with self._lock:
            if state.get("Stream") == "Open" and state.get("Data") == "Ok":
                self._bad.pop(ric, None)
            else:
                text = state.get("Text") or state.get("Code") or ""
                self._bad[ric] = f"{state.get('Stream')}/{state.get('Data')} {text}".strip()
            self._dirty = True

    def _tick(self, now) -> None:
        self.last_tick_at = now or datetime.now()
        self._dirty = True

    def take_dirty(self) -> bool:
        """前回から変化があったか(呼ぶと変化なしに戻す)。"""
        with self._lock:
            dirty, self._dirty = self._dirty, False
            return dirty

    def all_bad(self) -> bool:
        with self._lock:
            return bool(self.dataset.rics) and all(ric in self._bad for ric in self.dataset.rics)

    def bad(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._bad)

    def rows(self) -> List[list]:
        """ブックが読む形の行(live_feed.toml の並び)。"""
        with self._lock:
            return [self._row(label, ric) for label, ric in self.dataset.rows]

    def _row(self, label, ric) -> list:
        f = None if ric in self._bad else self._fields.get(ric)
        if self.dataset.kind == "vol":  # プレミアムのまま(書く前に LiveFeed がvolに換える)
            return [label, ric, _number(f.get("PRIMACT_1")) if f else None]
        if self.dataset.kind == "fut":
            if not f:
                return [label, None, None, None, None]
            return [
                label, _number(f.get("BID")), _number(f.get("ASK")), _number(f.get("CF_LAST")),
                _date(f.get("DELIV_DATE")),
            ]
        if self.dataset.kind == "jgb":
            if not f:
                return [label, None, None, None, None]
            return [
                label, _mid(f.get("RT_YIELD_1"), f.get("SEC_YLD_1")), code_from_ric(f.get("BKGD_REF") or ""),
                _date(f.get("MATUR_DATE")), _number(f.get("COUPN_RATE")),
            ]
        if not f:
            return [label, None, None, None]
        mid = _mid(f.get("BID"), f.get("ASK"))
        start = _date(f.get("GV1_DATE")) or _date(f.get("START_DT"))
        end = _date(f.get("GV2_DATE")) or _date(f.get("MATUR_DATE"))
        return [label, mid, start, end]


def _mid(bid, ask) -> Optional[float]:
    """BIDとASKのミッド。片側だけなら空欄(黙って片側の値を使わない)。"""
    bid, ask = _number(bid), _number(ask)
    return (bid + ask) / 2 if bid is not None and ask is not None else None


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value)


def _date(value) -> Optional[datetime]:
    """LSEGの日付("YYYY-MM-DD")を datetime に(live_store が日付として保存する)。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ── ボラの計算(プレミアム → 営業日ベースのvol) ─────────────────────────────

class VolCalculator:
    """kind="ois" の行でカーブを組み、kind="vol" の行のプレミアムをvolに換える。"""

    def __init__(self, curve_config: Path = CURVE_CONFIG):
        from engine.common.curve import get_curve_builder
        from engine.common.morning_batch import load_config as load_curve_config

        config = load_curve_config(curve_config)
        self.tenors = config.tenors
        self.builder = get_curve_builder(config.builder)

    def rows(self, premium_rows: List[list], swap_rows: List[list], now: datetime) -> List[list]:
        """[銘柄, RIC, プレミアム] → [銘柄, RIC, vol, プレミアム, σ√T]。volの満期までの残りは now の時刻で数える
        (日中の残りも減らす。engine/common/option/term.py の Continuous)。σ√T(bp)は数え方に依らない。
        カーブを組めなければ例外。"""
        import QuantLib as ql

        from engine.common.option.swaption.convert import PremiumConverter

        quotes = {str(r[0]).strip().upper(): r[1] for r in swap_rows if r and r[1] is not None}
        selected = {t: quotes[t] for t in self.tenors if t in quotes}
        if not any(t != "O/N" for t in selected):
            raise ValueError("カーブを組むスワップのレートがありません")
        trade_date = now.date()
        result = self.builder(trade_date, selected)
        ql.Settings.instance().evaluationDate = ql.Date.from_date(trade_date)
        converter = PremiumConverter(result.curve, trade_date, when=now)
        out = []
        for label, ric, premium in premium_rows:
            v = converter.convert(label, premium)
            out.append([label, ric, v.vol, premium, v.stdev] if v is not None else [label, ric, None, premium, None])
        return out


# ── LSEGとの接続 ─────────────────────────────────────────────────────────────

class LsegConnection:
    """LSEGのデスクトップセッション(Workspaceが起動・ログイン中であること)と、データセットごとの購読。"""

    def __init__(self, feed: "LiveFeed", app_key: Optional[str] = None):
        import lseg.data as ld
        from lseg.data.session import EventCode
        from lseg.data.content import pricing

        self._ld = ld
        self._streams = []
        down = {EventCode.StreamDisconnected, EventCode.StreamReconnecting, EventCode.StreamAuthenticationFailed,
                EventCode.SessionDisconnected, EventCode.SessionReconnecting, EventCode.SessionAuthenticationFailed}
        up = {EventCode.StreamAuthenticationSuccess}

        def on_event(code, message, session):
            if code in down:
                feed.on_connection_event(RECONNECTING, f"{code.name} {_short(message)}")
            elif code in up:
                feed.on_connection_event(FEED_OK, "")

        self._session = ld.open_session(app_key=app_key) if app_key else ld.open_session()
        self._session.on_event(on_event)
        try:
            for ds in feed.datasets.values():
                stream = pricing.Definition(ds.dataset.rics, fields=list(ds.dataset.fields)).get_stream()
                stream.on_refresh(ds.on_refresh).on_update(ds.on_update).on_status(ds.on_status)
                stream.open()  # 全銘柄の最初の値(または状態)が届くまで待つ
                self._streams.append(stream)
                log.info("%s: %d銘柄を購読しました", ds.dataset.name, len(ds.dataset.rows))
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for stream in self._streams:
            try:
                stream.close()
            except Exception:
                log.exception("購読を閉じられませんでした")
        self._streams = []
        try:
            self._ld.close_session()
        except Exception:
            log.exception("セッションを閉じられませんでした")


def _short(message, limit=200) -> str:
    text = str(message.get("State", message) if isinstance(message, dict) else message)
    return text if len(text) <= limit else text[:limit] + "…"


# ── フィード本体 ─────────────────────────────────────────────────────────────

class LiveFeed:
    """購読の管理(開く・開き直す)と、data/live.db への書き込み(値・ハートビート)。"""

    def __init__(self, config: FeedConfig, store: Optional[LiveStore] = None,
                 connect: Optional[Callable[["LiveFeed"], object]] = None, pid: Optional[int] = None,
                 vol_calculator: Optional[VolCalculator] = None):
        self.config = config
        self.store = store or LiveStore()
        self.datasets: Dict[str, DatasetFeed] = {d.name: DatasetFeed(d) for d in config.datasets}
        self._connect = connect or (lambda feed: LsegConnection(feed, os.environ.get("LSEG_APP_KEY")))
        self.pid = os.getpid() if pid is None else pid
        self._lock = threading.Lock()
        self._state, self._message = CONNECTING, "接続しています"
        self._unhealthy_since: Optional[datetime] = None
        self._connection = None
        self._connecting = False
        self._last_write: Optional[datetime] = None
        self._last_heartbeat: Optional[datetime] = None
        needs_vol = any(d.kind == "vol" for d in config.datasets)
        self._vol_calculator = vol_calculator or (VolCalculator() if needs_vol else None)
        self._vol_errors: Dict[str, str] = {}  # ボラを計算できなかった理由(データセットごと)
        self._vol_written: Dict[str, datetime] = {}  # ボラを最後に計算した時刻(データセットごと)

    # 接続の状態(LSEGのイベントのコールバックからも呼ばれる)
    def set_connection(self, state: str, message: str) -> None:
        with self._lock:
            if (state, message) != (self._state, self._message):
                log.info("接続の状態: %s %s", state, message)
            self._state, self._message = state, message

    def on_connection_event(self, state: str, message: str) -> None:
        """LSEGのセッションのイベント。購読を開いている途中の「接続できた」は無視する
        (全銘柄の最初の値が揃うまでは ok にしない。揃ったら _reconnect が ok にする)。"""
        if state == FEED_OK and self._connecting:
            return
        self.set_connection(state, message)

    def statuses(self, now: datetime, state: Optional[str] = None) -> List[FeedStatus]:
        """データセットごとの状態(ハートビートとして書く)。"""
        with self._lock:
            conn_state, conn_message = self._state, self._message
        result = []
        for name, ds in self.datasets.items():
            st, msg = (state, "") if state else (conn_state, conn_message)
            if st == FEED_OK and name in self._vol_errors:
                msg = f"ボラを計算できません(値は空欄): {self._vol_errors[name]}"
            elif st == FEED_OK:
                bad = ds.bad()
                if ds.all_bad():
                    st, msg = SUSPECT, f"全{len(bad)}銘柄が異常(例 {next(iter(bad.items()))})"
                elif bad:
                    msg = f"{len(bad)}銘柄が異常(値は空欄): {', '.join(sorted(bad)[:5])}"
            result.append(FeedStatus(name, st, msg, now, ds.last_tick_at,
                                     self.config.timing.stale_after_sec, self.pid))
            if ds.dataset.kind == "vol":  # σ√T のデータセットは元のデータセットと同じ状態
                result.append(result[-1]._replace(dataset=stdev_dataset(name)))
        return result

    def check_single_instance(self, now: datetime) -> None:
        """別のフィードが動いていれば起動しない(同じDBに2つが書くと、止めた方の状態が混ざる)。"""
        for s in self.store.feed_statuses():
            if s.pid != self.pid and s.state != FEED_STOPPED and \
                    (now - s.heartbeat_at).total_seconds() <= s.stale_after_sec:
                raise SystemExit(f"別のフィード(pid {s.pid})が動いています。先にそちらを止めてください")

    def step(self, now: datetime) -> None:
        """メインループの1回分。値とハートビートを書き、必要なら購読を開き直す。"""
        timing = self.config.timing
        heartbeat_due = self._last_heartbeat is None or             (now - self._last_heartbeat).total_seconds() >= timing.heartbeat_sec
        # ハートビートの前には必ず値を書く(ok と書いた時点で、DBの値がそれより古くないように)
        if heartbeat_due or self._last_write is None or                 (now - self._last_write).total_seconds() >= timing.write_interval_sec:
            self._last_write = now
            dirty = {name: ds.take_dirty() for name, ds in self.datasets.items()}
            for name, ds in self.datasets.items():
                if ds.dataset.kind != "vol" and dirty[name]:
                    self.store.publish(name, ds.rows(), now=now)
            for name, ds in self.datasets.items():
                if ds.dataset.kind != "vol":
                    continue
                last = self._vol_written.get(name)
                due = last is None or (now - last).total_seconds() >= timing.vol_refresh_sec
                if dirty[name] or dirty[ds.dataset.curve] or due:
                    self._vol_written[name] = now
                    rows = self._vol_rows(name, ds, now)
                    self.store.publish(name, [r[:4] for r in rows], now=now)
                    self.store.publish(stdev_dataset(name), [[label, ric, stdev, premium]
                                                             for label, ric, _, premium, stdev in rows], now=now)
        if heartbeat_due:
            self._last_heartbeat = now
            statuses = self.statuses(now)
            self.store.write_feed_status(statuses)
            self._watch(now, statuses)

    def _vol_rows(self, name: str, ds: DatasetFeed, now: datetime) -> List[list]:
        premiums = ds.rows()
        try:
            rows = self._vol_calculator.rows(premiums, self.datasets[ds.dataset.curve].rows(), now)
        except Exception as e:  # カーブを組めない等。黙って古い値を使わず空欄にする
            message = str(e)
            if self._vol_errors.get(name) != message:
                log.warning("%s: ボラを計算できません: %s", name, message)
            self._vol_errors[name] = message
            return [[label, ric, None, premium, None] for label, ric, premium in premiums]
        if name in self._vol_errors:
            log.info("%s: ボラの計算が戻りました", name)
            del self._vol_errors[name]
        return rows

    def _watch(self, now: datetime, statuses: List[FeedStatus]) -> None:
        """正常でない状態が resubscribe_after_sec 続いたら、セッションと購読を開き直す。"""
        if all(s.state == FEED_OK for s in statuses):
            self._unhealthy_since = None
            return
        if self._unhealthy_since is None:
            self._unhealthy_since = now
        if self._connection is not None and not self._connecting and \
                (now - self._unhealthy_since).total_seconds() >= self.config.timing.resubscribe_after_sec:
            log.warning("接続が戻らないので、セッションと購読を開き直します")
            self._unhealthy_since = now
            self.connect_async()

    def connect_async(self) -> None:
        """(開き直すときは閉じてから)接続を別スレッドで開く。開いている間もハートビートは書き続ける。"""
        if self._connecting:
            return
        self._connecting = True
        threading.Thread(target=self._reconnect, daemon=True).start()

    def _reconnect(self) -> None:
        try:
            old, self._connection = self._connection, None
            if old is not None:
                self.set_connection(CONNECTING, "開き直しています")
                old.close()
            self.set_connection(CONNECTING, "接続しています")
            self._connection = self._connect(self)
            self.set_connection(FEED_OK, "")
        except Exception as e:
            log.exception("LSEGに接続できませんでした")
            self.set_connection(RECONNECTING, f"接続できません: {e}")
            self._connection = _Retry()  # resubscribe_after_sec 後に _watch がもう一度開く
        finally:
            self._connecting = False

    def stop(self, now: datetime) -> None:
        """購読を閉じ、状態を stopped にして書く。"""
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()
        self.store.write_feed_status(self.statuses(now, state=FEED_STOPPED))

    def run(self, stop: Optional[threading.Event] = None, tick_sec: float = 0.2) -> None:
        stop = stop or threading.Event()
        self.check_single_instance(datetime.now())
        self.connect_async()
        last_summary = time.monotonic()
        try:
            while not stop.is_set():
                self.step(datetime.now())
                if time.monotonic() - last_summary >= 60:
                    last_summary = time.monotonic()
                    for s in self.statuses(datetime.now()):
                        tick = f"{s.last_tick_at:%H:%M:%S}" if s.last_tick_at else "なし"
                        log.info("%s: %s 最後の受信 %s %s", s.dataset, s.state, tick, s.message)
                stop.wait(tick_sec)
        finally:
            self.stop(datetime.now())
            log.info("フィードを停止しました")


class _Retry:
    """接続に失敗したときの目印(閉じるものは無い)。"""

    def close(self) -> None:
        pass


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="LSEGのリアルタイムのレートを data/live.db に書き続ける")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="設定ファイル(既定 live_feed.toml)")
    args = parser.parse_args(argv)

    LIVE_DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOG_PATH, encoding="utf-8")],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # Workspaceへの接続のたびのHTTPのログは出さない
    config = load_config(args.config)
    log.info("フィードを起動します(設定 %s、%s)", args.config,
             ", ".join(f"{d.name} {len(d.rows)}銘柄" for d in config.datasets))
    try:
        LiveFeed(config).run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
