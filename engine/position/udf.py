"""
ポジション・リスク管理のブック(PositionSheet.xlsm)のUDF。

■ 設計方針(他のブックと同じ)
  - UDFにするのは、QuantLibが要る日中の取引・現物(Raw_JGB)・現物オプションのデルタ・ガンマと、DBの引け値の
    読み出しだけ。
    会社のリスクの抽出・今のデルタ(SOD + ガンマ × Move + 今日の取引)・合計はExcelの数式(四則演算)で計算する。
  - 計算方法は「手動」+ Shift+F9。UDFは非volatile。TODAY()は引数に使わない(評価日はTradeDate、空欄・未来日はエラー)。
  - 配列はそのまま返し、Excelの動的配列のスピルに任せる(@xw.ret(expand=...)は使わない)。

■ 単位・符号
  想定元本・額面: 百万円。デルタ: 百万円/bp(金利が1bp上がったときのPVの変化)。ガンマ: 百万円/bp²。

■ 引数(共通)
  pillars: グリッドのピラーの縦の並び(短い順)。結果の行はこの並び。
  real_time_range: フラグ/Ticker/Value の範囲(Positionシートのピラーの行)。評価日が今日ならライブ
    (他のブックと同じ udf_common._market)。
"""

from typing import List, Optional, Tuple

import QuantLib as ql
import xlwings as xw

from engine.common import do_spread_source, udf_common
from engine.common.conventions import CALENDAR
from engine.common.curve import spot_date_for
from engine.common.history import normalize_label
from engine.common.historical_store import HistoricalStore
from engine.common.option.swaption import convert as swaption
from engine.common.option.term import parse_mode
from engine.common.udf_common import _is_blank, _to_date
from engine.position import (bond_options, bond_vega, bonds,forwards, futures, futures_options, intraday, jgb_curve, market_view,
                             pillars as grid_pillars, swaptions, trades, vega)


def _labels(values) -> Tuple[str, ...]:
    return tuple(str(v).strip() for v in (values or []) if not _is_blank(v))


def _number(value, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name}が数値ではありません: {value!r}") from None


def _optional_number(value, name: str) -> Optional[float]:
    return None if _is_blank(value) else _number(value, name)


def _rows(table) -> List[list]:
    return [list(r) if r is not None else [] for r in (table or [])]


def _deltas_row(deltas: dict, pillars: Tuple[str, ...]) -> list:
    """{カーブのラベル(小文字): デルタ} → ピラーの並び(カーブに使っていないピラーは0)。並びに無いテナー(4M等)は
    長さがそれ以上で一番短いピラーにまとめる(engine/position/pillars.py)。"""
    return grid_pillars.rebucket(deltas, pillars)


def _blank_row(n: int) -> list:
    return [""] * n


def _date_or_period(value):
    """日付(datetime・シリアル値)は日付に、それ以外(「5Y」等)は文字列のまま。"""
    if hasattr(value, "year") or (isinstance(value, (int, float)) and not isinstance(value, bool)):
        return _to_date(value)
    return str(value).strip()


def _db_key() -> Optional[int]:
    store = HistoricalStore()
    return store.db_path.stat().st_mtime_ns if store.exists() else None


@xw.func
def PosBaseDate(trade_date=None):
    """会社のリスクの基準日(引け値を読む日付。Control!B7 =PosBaseDate(TradeDate)、名前BaseDate)。取引日より前で、
    DBにカーブがある直近の日付(取引日が今日なら、朝バッチが置いた昨日の引け)。取引日の空欄・未来日はエラー
    (docs/decisions.md の「評価日」)。"""
    trade = udf_common._required_date(trade_date)
    with udf_common._historical_store() as store:
        dates = [x for x in store.dates() if x < trade]
    if not dates:
        raise ValueError(f"DBに取引日 {trade} より前のカーブがありません(朝バッチを流してください)")
    return dates[-1]


@xw.func
@xw.arg("pillars", ndim=1)
def PosCloseRates(pillars, as_of_date) -> List[list]:
    """DBのその日の引け値(%、ピラーの並びの縦1列。O/NはTONA実績、値が無いピラーは空欄)。
    PositionシートのMove(今のレート − 会社のリスクの基準日の引け)の基準に使う。"""
    d = _to_date(as_of_date)
    if d is None:
        raise ValueError("日付を入れてください(会社のリスクの基準日)")
    with udf_common._historical_store() as store:
        quotes = {normalize_label(k): v for k, v in store.quotes_on(d).items()}
        fixing = store.fixings().get(d)
    if not quotes:
        raise ValueError(f"{d}の引け値がDBにありません")
    if fixing is not None:
        quotes["O/N"] = fixing
    return [[quotes.get(normalize_label(p), "")] for p in _labels(pillars)]



@xw.func
@xw.arg("pillars", ndim=1)
def PosCloseDoSpreads(pillars, as_of_date) -> List[list]:
    """DBのその日のDO spread(DTIBOR − TONA、bp)。行 = ピラーの並び、列 = 1M・3M・6M DTIBOR。1年未満・クオートの
    無いピラーは空欄(1年未満のDOは補わない)。引けはTraditionの15:00 JST以前の最後のミッドで、会社のTIBORの引けを
    取り込むまでの代わり(engine/common/do_spread_source.py)。PositionシートのDO move(今 − 基準日)の基準に使う。"""
    d = _to_date(as_of_date)
    if d is None:
        raise ValueError("日付を入れてください(会社のリスクの基準日)")
    with udf_common._historical_store() as store:
        spreads = store.do_spreads_on(d)
    if not spreads:
        raise ValueError(f"{d}のDO spreadがDBにありません(朝バッチを流してください)")
    rows = []
    for p in _labels(pillars):
        t = do_spread_source.tenor_of_pillar(p)
        rows.append([spreads.get(i, {}).get(t, "") if t else "" for i in do_spread_source.INDICES])
    return rows


@xw.func
@xw.arg("expiries", ndim=1)
@xw.arg("tails", ndim=1)
def PosCloseVols(expiries, tails, time_decay, as_of_date) -> List[list]:
    """DBのその日のスワップションATMノーマルvol(bp/年、営業日ベース)。行=満期、列=原資産(値が無ければ空欄)。
    Positionシートのボラの動き(今のvol − 会社のリスクの基準日の引け)の基準に使う。time_decay: ControlのTime decay
    (DBのvolを σ√T に戻し、その数え方の基準日の日数で割り直す。Continuous ならDBの値のまま)。"""
    mode = parse_mode(time_decay)
    d = _to_date(as_of_date)
    if d is None:
        raise ValueError("日付を入れてください(会社のリスクの基準日)")
    with udf_common._historical_store() as store:
        vols = {normalize_label(k): v for k, v in store.vol_quotes().get(d, {}).items()}
    if not vols:
        raise ValueError(f"{d}のvolがDBにありません")
    rows = []
    for e in _labels(expiries):
        row = []
        for t in _labels(tails):
            v = vols.get(normalize_label(f"{e}x{t}"), "")
            try:
                row.append(swaption.close_vol_in_mode(v, d, f"{e}x{t}", mode) if v != "" else "")
            except ValueError:
                row.append("")
        rows.append(row)
    return rows

@xw.func(volatile=True)
@xw.arg("expiries", ndim=1)
def PosVolCalendarFactor(expiries, time_decay, trade_date=None) -> List[list]:
    """営業日ベースのvol(DB・フィード)→ 暦日ベースのvol(bp/年)の掛け目の縦1列(満期の並び)。
    = √(取引日から満期日までの営業日数/252) × √(365/暦日数)。会社のベガは暦日の年率のvolで微分した値なので、
    Positionのボラの動きは暦日ベースで見る(ユーザー指示、2026-11-10)。trade_date: 取引日(必須。今日ならライブのvol)。
    引けのvolには基準日を渡す。今日なら今の時刻で数える(ライブのvolと同じ。日中に変わるので volatile)。
    time_decay: ControlのTime decay(営業日数・暦日数とも、その数え方。volと同じ数え方にする)。"""
    mode = parse_mode(time_decay)
    when = udf_common._valuation_moment(trade_date)
    return [[swaption.calendar_factor(when, e, mode)] for e in _labels(expiries)]


@xw.func
def PosBusinessDays(start_date, end_date=None) -> int:
    """start_date から end_date(空欄なら今日)までの営業日数(ql.Japan。基準日の翌営業日から今日までを数える)。
    現物オプションのセータ(1営業日)のPLに掛ける。"""
    a = _to_date(start_date)
    if a is None:
        raise ValueError("日付を入れてください(基準日)")
    b = _to_date(end_date) or udf_common._today()
    return CALENDAR.businessDaysBetween(ql.Date.from_date(a), ql.Date.from_date(b), False, True)


@xw.func
def PosExpiryCutoff(trade_date, days):
    """満期が近いとしてCloseから外すオプションの境目の日付 = 取引日の days 営業日後(ql.Japan。0なら取引日)。
    満期(行使日・取引最終日)がこの日以前で基準日より後のオプションは、CloseのリスクとPLから外してExpiryシートで見る。"""
    d = _to_date(trade_date)
    if d is None:
        raise ValueError("取引日を入れてください(ControlのTradeDate)")
    n = _number(days, "Near expiry (bd)")
    if n < 0 or n != int(n):
        raise ValueError(f"Near expiry (bd)は0以上の整数にしてください: {days!r}")
    return CALENDAR.advance(ql.Date.from_date(d), int(n), ql.Days).to_date()


@xw.func
@xw.arg("dates", ndim=1)
def PosBusinessDaysTo(trade_date, dates) -> List[list]:
    """取引日から各日付までの営業日数(ql.Japan、取引日 = 0・翌営業日 = 1。日付が取引日より前なら負)。
    空欄の行は空欄。Expiryシートの満期までの残り日数。"""
    d = _to_date(trade_date)
    if d is None:
        raise ValueError("取引日を入れてください(ControlのTradeDate)")
    a = ql.Date.from_date(d)
    out = []
    for v in _column(dates):
        e = None if _is_blank(v) else _to_date(v)
        if e is None:
            out.append([""])
            continue
        b = ql.Date.from_date(e)
        if b >= a:
            out.append([CALENDAR.businessDaysBetween(a, b, False, True)])
        else:
            out.append([-CALENDAR.businessDaysBetween(b, a, False, True)])
    return out


@xw.func
def PosBusinessDates(trade_date, count) -> List[list]:
    """取引日から count 個の営業日(ql.Japan。1行目 = 取引日、k行目 = 取引日の k−1 営業日後)の縦1列。
    StrikeMapシートの行(満期の日付)。各日の`PosBusinessDaysTo`は行の番号(0始まり)と一致する。"""
    d = _to_date(trade_date)
    if d is None:
        raise ValueError("取引日を入れてください(ControlのTradeDate)")
    n = _number(count, "count")
    if n < 1 or n != int(n):
        raise ValueError(f"countは1以上の整数にしてください: {count!r}")
    a = ql.Date.from_date(d)
    return [[CALENDAR.advance(a, k, ql.Days).to_date()] for k in range(int(n))]


@xw.func
@xw.arg("datasets", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("tails", ndim=1)
@xw.arg("vegas", ndim=1)
@xw.arg("expiry_labels", ndim=1)
@xw.arg("tail_labels", ndim=1)
def PosVegaGrid(datasets, expiries, tails, vegas, dataset, expiry_labels, tail_labels) -> List[list]:
    """会社のベガ(Raw_IRVOLの列: dataset・満期・原資産・ベガ)を、行=expiry_labels × 列=tail_labels の格子に
    振り分けた合計(engine/position/vega.py。格子に無い満期・原資産は前後の点に年数で線形に分け、最も短い点より
    短い満期は最も短い点に全部。単位は生シートのまま(円)。どの行も載らないマスは空欄)。"""
    return vega.company_grid(list(datasets or []), list(expiries or []), list(tails or []), list(vegas or []),
                             dataset, _labels(expiry_labels), _labels(tail_labels))


# ---------------------------------------------------------------------------
# 日中の取引(Positionシートの下段。OIS・現物)のデルタ・ガンマ(engine/position/intraday.py)
# ---------------------------------------------------------------------------

INTRADAY_HEADER = ["Rate", "PV", "DV01", "Gamma", "Pillar", "Trade move", "Message"]
GRID_HEADER = ["Delta Swap", "Delta Bond", "Gamma Swap", "Gamma Bond"]
_STATUS_FILTERS = {"DONE": (intraday.DONE,), "WHATIF": (intraday.WHAT_IF,), "ALL": intraday.STATUSES}

# 直近の計算結果(PosIntradayRiskとPosIntradayGridが同じ入力で1回だけ計算するため)。キーは取引の表・
# カーブのスナップショット・DBの更新時刻
_intraday_cache: dict = {}


def _intraday_input(row) -> Optional[intraday.IntradayTrade]:
    """[Status, Product, Start, Tenor/End, Code, Notional, Side, Rate] → IntradayTrade(Productが空の行はNone)。
    OIS: Start(空欄=スポット)・Tenor/End・Notional・Side(Pay/Rec)・Rate(固定金利%、空欄=パー)。
    Bond: Code・Notional(額面)・Side(Buy/Sell)・Rate(単利%、空欄=DBの引け値)。"""
    row = row + [None] * (8 - len(row))
    status, product, start, tenor, code, notional, side, rate = row[:8]
    if _is_blank(product):
        return None
    product = intraday.parse_product(product)
    status = intraday.parse_status(status)
    if product == intraday.OIS:
        if _is_blank(tenor):
            raise ValueError("Tenor/Endが空欄です")
        swap = trades.Trade(
            None if _is_blank(start) else _date_or_period(start), _date_or_period(tenor),
            _number(notional, "Notional"), side, _optional_number(rate, "Rate"),
        )
        trades.parse_pay_rec(side)
        return intraday.IntradayTrade(status, product, swap=swap)
    if _is_blank(code):
        raise ValueError("現物のCodeが空欄です")
    face = abs(_number(notional, "Notional")) * intraday.bond_sign(side)
    return intraday.IntradayTrade(
        status, product, bond=bonds.BondPosition(str(code), face, _optional_number(rate, "Rate")),
    )


def _freeze(rows) -> tuple:
    return tuple(tuple("" if v is None else v for v in r) for r in rows)


def _intraday(trade_table, real_time_range, valuation_date) -> List[object]:
    """取引の表の行ごとの IntradayRisk / 例外 / None(入力の行と同じ並び)。同じ入力なら前の結果を返す。"""
    rows = _rows(trade_table)
    curves = udf_common._market(real_time_range, valuation_date)
    key = (_freeze(rows), curves.snapshot, _db_key())
    if key in _intraday_cache:
        return _intraday_cache[key]
    parsed: List[Optional[intraday.IntradayTrade]] = []
    errors = {}
    for n, row in enumerate(rows):
        try:
            parsed.append(_intraday_input(row))
        except ValueError as e:
            parsed.append(None)
            errors[n] = e
    if any(t is not None and t.product == intraday.BOND for t in parsed):
        with udf_common._historical_store() as store:
            results = intraday.intraday_risks(curves, store, parsed)
    else:
        results = intraday.intraday_risks(curves, None, parsed)
    results = [errors.get(n, r) for n, r in enumerate(results)]
    _intraday_cache.clear()  # 直近1件だけ保持
    _intraday_cache[key] = results
    return results


@xw.func
@xw.arg("trade_table", ndim=2)
@xw.arg("pillars", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosIntradayRisk(trade_table, pillars, real_time_range, valuation_date=None) -> List[list]:
    """
    日中の取引の行ごとの要約(engine/position/intraday.py)。
    trade_table: [Status, Product, Start, Tenor/End, Code, Notional(百万円), Side, Rate(%)] の行(見出しなし)。
      Status: Done(約定済み)/ What-if(検討中)。Product: OIS / Bond。Productが空欄の行は計算しない。
    返り値: 見出し行 [Rate, PV, DV01, Gamma, Pillar, Trade move, Message] + 入力と同じ行数。
      Rate: 計算に使った金利(OISは固定金利、現物は単利)。PV: OISのPV(百万円、現物は空欄)。
      DV01・Gamma: pillarsのピラーのデルタ・ガンマの合計(百万円/bp、百万円/bp²)。
      Pillar・Trade move: 現物を載せたピラーと、約定の複利 − DBの引けの複利(bp。Rate空欄なら0、OISは空欄)。
      現物のPLはシートで デルタ × (BondのMove − Trade move) + ½ × ガンマ × (…)² にする。
    """
    labels = _labels(pillars)
    out = [list(INTRADAY_HEADER)]
    for r in _intraday(trade_table, real_time_range, valuation_date):
        if isinstance(r, Exception):
            out.append(_blank_row(len(INTRADAY_HEADER) - 1) + [str(r)])
        elif r is None:
            out.append(_blank_row(len(INTRADAY_HEADER)))
        else:
            out.append([
                r.rate, "" if r.pv is None else r.pv,
                sum(_deltas_row(r.deltas, labels)), sum(_deltas_row(r.gammas, labels)),
                grid_pillars.display_label(r.pillar, labels) if r.pillar and labels else (r.pillar or ""),
                "" if r.trade_move is None else r.trade_move,
                "" if r.product == intraday.OIS or r.trade_move is not None
                else "約定の利回りとの差を出せません(DBに引け値がありません)",
            ])
    return out


@xw.func
@xw.arg("trade_table", ndim=2)
@xw.arg("pillars", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosIntradayGrid(trade_table, pillars, real_time_range, valuation_date=None, status="Done") -> List[list]:
    """
    日中の取引のピラーごとの合計(PositionシートのToday の列)。引数はPosIntradayRiskと同じ。
    status: Done(既定)/ What-if / All のどれの取引を足すか。エラーの行は足さない(PosIntradayRiskのMessageで確かめる)。
    返り値: 見出し行 [Delta Swap, Delta Bond, Gamma Swap, Gamma Bond] + pillarsの並びの行。
      Swap = OIS、Bond = 現物。カーブに使っていないピラーは0。
    """
    key = str(status or "Done").strip().upper().replace("-", "").replace(" ", "")
    if key not in _STATUS_FILTERS:
        raise ValueError(f"statusは Done / What-if / All のどれかです: {status!r}")
    wanted = _STATUS_FILTERS[key]
    labels = _labels(pillars)
    sums = {p: [0.0] * len(labels) for p in ("delta_" + intraday.OIS, "delta_" + intraday.BOND,
                                              "gamma_" + intraday.OIS, "gamma_" + intraday.BOND)}
    for r in _intraday(trade_table, real_time_range, valuation_date):
        if not isinstance(r, intraday.IntradayRisk) or r.status not in wanted:
            continue
        for measure, values in (("delta_", r.deltas), ("gamma_", r.gammas)):
            acc = sums[measure + r.product]
            for i, v in enumerate(_deltas_row(values, labels)):
                acc[i] += v
    columns = [sums["delta_" + intraday.OIS], sums["delta_" + intraday.BOND],
               sums["gamma_" + intraday.OIS], sums["gamma_" + intraday.BOND]]
    return [list(GRID_HEADER)] + [list(row) for row in zip(*columns)]


# ---------------------------------------------------------------------------
# Fwd(n年先1年)で取り除くリスクのスポット換算(Positionシートの分解の列。engine/position/forwards.py)
# ---------------------------------------------------------------------------

_forward_cache: dict = {}


@xw.func
@xw.arg("pillars", ndim=1)
@xw.arg("risks", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosForwardSpotDeltas(pillars, risks, real_time_range, valuation_date=None) -> List[list]:
    """
    ピラーの行ごとに入れた「そのピラーの年限先1年のFwd」のリスク(百万円/bp)を、スポットのピラーのデルタに直す。
    pillars: Positionのピラーの列。risks: 同じ並びのFwdのリスクの列(空欄・0は無し)。
    real_time_range・valuation_date: PosIntradayRiskと同じ(日中の取引と同じカーブ)。
    返り値: pillarsの並びの行 × [Notional(その行のFwdの想定元本、百万円、Recが正), Spot delta(全行のFwdの合計)]。
    """
    labels = tuple(str(v).strip() for v in (pillars or []))
    values = [_optional_number(v, "Fwdのリスク") for v in (risks or [])]
    curves = udf_common._market(real_time_range, valuation_date)
    key = (labels, tuple(values), curves.snapshot, _db_key())
    if key not in _forward_cache:
        _forward_cache.clear()  # 直近1件だけ保持
        _forward_cache[key] = forwards.forward_risks(curves, labels, values)
    rows = _forward_cache[key]
    notionals = {r.pillar: r.notional for r in rows}
    spot = _deltas_row(forwards.total_deltas(rows), labels)
    return [[notionals.get(p, ""), spot[i]] for i, p in enumerate(labels)]


# ---------------------------------------------------------------------------
# 現物のポジション(会社のファイルのRaw_JGB。engine/position/bonds.py)
# ---------------------------------------------------------------------------

JGB_HEADER = ["Code", "Coupon", "Maturity", "Yield", "Compound", "MD", "Convexity", "Pillar", "Delta", "Gamma",
              "Message"]
JGB_GRID_HEADER = ["Delta", "Gamma"]
# Raw_JGBの Closing Mark S Yld は小数(0.03825 = 3.825%)。%として読むと利回りが1/100になり、単価・MDが膨らむ
# (JX92の20億でMD 17.1 → 21.5、デルタ −3.6 → −9.6百万円/bp)。値の大きさで単位を判別しない(短い年限は0.5%未満もある)。
RAW_JGB_YIELD_TO_PERCENT = 100.0


def _column(values) -> list:
    if values is None:
        return []
    return list(values) if isinstance(values, (list, tuple)) else [values]


def _jgb_rows(ids, maturities, faces, yields, pillars, base_date) -> List[object]:
    """Raw_JGBの行ごとの (BondRisk, ピラー) / 例外 / None(IDか額面が空欄・額面0の行)。"""
    d = _base_date(base_date)
    ids, maturities, faces, yields = (_column(v) for v in (ids, maturities, faces, yields))
    n = len(ids)
    for name, col in (("Maturity", maturities), ("Nominal", faces), ("Yield", yields)):
        if col and len(col) != n:
            raise ValueError(f"Instrument IDと{name}の行数が違います({n}行と{len(col)}行)")
    labels = _labels(pillars)

    def compute():
        pillar_list = bonds.pillar_dates(labels, spot_date_for(d))
        out: List[object] = []
        with udf_common._historical_store() as store:
            for i in range(n):
                face = faces[i] if faces else None
                if _is_blank(ids[i]) or _is_blank(face) or face == 0:
                    out.append(None)
                    continue
                try:
                    code = bonds.jgb_code(ids[i])
                    y = _optional_number(yields[i], "Yield") if yields else None
                    if y is not None:
                        y *= RAW_JGB_YIELD_TO_PERCENT
                    r = bonds.bond_risk(store, bonds.BondPosition(code, _number(face, "Nominal"), y), d)
                    m = _to_date(maturities[i]) if maturities and not _is_blank(maturities[i]) else None
                    if m is not None and m != r.maturity:
                        raise ValueError(f"{code}の償還日がDB({r.maturity})と違います: {m}")
                    out.append((r, bonds.bucket(r.maturity, pillar_list)))
                except Exception as e:  # 行ごとにメッセージを出して他の行は続ける
                    out.append(e)
        return out

    return _cached("jgb", (_freeze([ids, maturities, faces, yields]), labels, d), compute)


@xw.func
@xw.arg("ids", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("faces", ndim=1)
@xw.arg("yields", ndim=1)
@xw.arg("pillars", ndim=1)
def PosJgbRisk(ids, maturities, faces, yields, pillars, base_date) -> List[list]:
    """
    会社のファイルの現物(Raw_JGB)の行ごとのデルタ・ガンマ(修正デュレーション・コンベクシティ。bonds.py)。
    ids: Instrument ID(0-02-回号4桁-000種別)。maturities: Maturity(DBの償還日と照合、空欄なら照合しない)。
    faces: 額面(百万円、Yesterday)。yields: 単利(小数、Closing Mark S Yld。0.03825 = 3.825%、
      100倍して%で使う。空欄ならDBの基準日の引け値)。
    pillars: グリッドのピラー(満期が入る区間の長いほうに載せる)。base_date: 会社のリスクの基準日。
    返り値: 見出し行 [Code, Coupon, Maturity, Yield, Compound, MD, Convexity, Pillar, Delta, Gamma, Message] +
      入力と同じ行数(IDか額面が空欄・額面0の行は空欄)。Delta: 百万円/bp、Gamma: 百万円/bp²。
    """
    out = [list(JGB_HEADER)]
    for row in _jgb_rows(ids, maturities, faces, yields, pillars, base_date):
        if row is None:
            out.append(_blank_row(len(JGB_HEADER)))
        elif isinstance(row, Exception):
            out.append(_blank_row(len(JGB_HEADER) - 1) + [str(row)])
        else:
            r, label = row
            out.append([r.code, r.coupon, r.maturity, r.simple_yield, r.compound_yield, r.modified_duration,
                        r.convexity, label, r.delta, r.gamma, ""])
    return out


@xw.func
@xw.arg("ids", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("faces", ndim=1)
@xw.arg("yields", ndim=1)
@xw.arg("pillars", ndim=1)
def PosJgbGrid(ids, maturities, faces, yields, pillars, base_date) -> List[list]:
    """Raw_JGBのデルタ・ガンマのピラーごとの合計。見出し行 [Delta, Gamma] + pillarsの並びの行。
    引数はPosJgbRiskと同じ。エラーの行は足さない(PosJgbRiskのMessageで確かめる)。"""
    labels = _labels(pillars)
    deltas: dict = {}
    gammas: dict = {}
    for row in _jgb_rows(ids, maturities, faces, yields, pillars, base_date):
        if isinstance(row, tuple):
            r, label = row
            key = label.lower()
            deltas[key] = deltas.get(key, 0.0) + r.delta
            gammas[key] = gammas.get(key, 0.0) + r.gamma
    return [list(JGB_GRID_HEADER)] + [list(x) for x in zip(_deltas_row(deltas, labels), _deltas_row(gammas, labels))]


@xw.func
def PosJgbCurve(base_date) -> List[list]:
    """
    基準日の引けの全銘柄のカーブ(CurveMapシート。engine/position/jgb_curve.py)。
    返り値: 見出し行 [Code, Kind, Maturity, Years, Simple, Compound, Close date, Current] + 銘柄の行(償還日の順)。
    Kind: 年限(2Y・5Y・10Y・20Y・30Y・40Y、グラフの色分け)。Years: 受渡日(T+1)からの残存年数。
    Simple・Compound: 引けの単利・半年複利(%)。Close date: 使った引けの日(全行で同じ。基準日以前で最新)。
    Current: 年限ごとのカレント(回号が一番大きい銘柄)ならTRUE(グラフの補助線)。
    矢印(銘柄ごとのデルタの合計・長さ・向き)はシートの数式。base_date: 会社のリスクの基準日。
    """
    d = _base_date(base_date)

    def compute():
        with udf_common._historical_store() as store:
            return [list(jgb_curve.HEADER)] + jgb_curve.curve_rows(store, d)

    return _cached("jgb_curve", (d,), compute)


# ---------------------------------------------------------------------------
# 現物オプションの約定(BondOptシート。engine/position/bond_options.py)
# ---------------------------------------------------------------------------

BOND_RISK_HEADER = ["Delta", "Gamma", "Theta"]

# Vol ratio用のスワップレート(DBの更新時刻ごと)と、表UDFの直近の結果(入力とDBの更新時刻がキー)
_bond_rates: Optional[bond_options.hv.CurveRates] = None
_bond_cache: dict = {}


def _base_date(value):
    d = _to_date(value)
    if d is None:
        raise ValueError("基準日を入れてください(ControlのBaseDate)")
    return d


def _cached(name: str, key: tuple, compute):
    full = (name, key, _db_key())
    if full not in _bond_cache:
        for k in [k for k in _bond_cache if k[0] == name]:
            del _bond_cache[k]  # UDFごとに直近1件だけ保持
        _bond_cache[full] = compute()
    return _bond_cache[full]


def _vol_rows(store, d) -> list:
    return [[label, v] for label, v in store.vol_quotes().get(d, {}).items()]


@xw.func
@xw.arg("codes", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("settles", ndim=1)
def PosBondOptMarket(codes, expiries, settles, time_decay, base_date, repo, window) -> List[list]:
    """現物オプションの行ごとの [Coupon, Maturity, Close yield, Close date, Spot price, Fwd clean, Fwd MD, Fwd DD,
    Swaption vol, Vol ratio, T, Message](基準日の引け。BondOptionの OptionMarketTable・VolRatioTable と同じ計算)。
    codes・expiries・settles: 約定の銘柄・行使日・行使後の受渡日(同じ行数の列)。repo: レポ(%)。window: HVの窓。
    time_decay: ControlのTime decay(T・ボラの格子の満期の軸の数え方。DBのvolもその数え方に直す)。"""
    mode = parse_mode(time_decay)
    d = _base_date(base_date)
    r = _optional_number(repo, "Repo")  # 空欄なら約定の行ごとにmessage(約定が無ければ何も出ない)

    def compute():
        global _bond_rates
        with udf_common._historical_store() as store:
            key = (str(store.db_path), store.db_path.stat().st_mtime_ns)
            if _bond_rates is None or _bond_rates.db_key != key:
                _bond_rates = bond_options.hv.CurveRates(store, key)
            _bond_rates.store = store
            return bond_options.market_rows(codes, expiries, settles, d, r, window, store, _bond_rates,
                                            swaption.close_vol_rows_in_mode(_vol_rows(store, d), d, mode), mode)

    return _cached("market", (_freeze([codes, expiries, settles]), d, r, window, mode), compute)


@xw.func
@xw.arg("names", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("marks", ndim=1)
def PosFutOptRisk(names, expiries, marks, time_decay, base_date, repo) -> List[list]:
    """
    長期国債先物オプション(Raw_JGBのNameが`債先`の行)の行ごとの [Contract, Type, Strike, Futures, T, Vol (%), Premium,
    Delta, Gamma, Vega, Theta, CTD, CF, dP, d2P, Message](基準日の引け、額面100円あたり。engine/position/futures_options.py)。
    names・expiries・marks: Raw_JGBの Name・Maturity(取引最終日)・Closing Mark Pr の列(同じ行数。FutOptシートが
    Holding Typeが`OPT`の行だけを渡す)。repo: レポ(%)。Nameが空欄の行は空欄。枚数・符号・百万円への換算、ピラーへの合計はシートの数式。
    time_decay: ControlのTime decay(T の数え方)。
    """
    mode = parse_mode(time_decay)
    d = _base_date(base_date)
    r = _optional_number(repo, "Repo")
    names, expiries, marks = (_column(v) for v in (names, expiries, marks))
    if not (len(names) == len(expiries) == len(marks)):
        raise ValueError(f"Name・Maturity・Closing Mark Prの行数が違います({len(names)}・{len(expiries)}・{len(marks)}行)")
    dates = [_to_date(e) if not _is_blank(e) else None for e in expiries]

    def compute():
        with udf_common._historical_store() as store:
            rows = futures_options.risk_rows(store, names, dates, marks, d, r, mode)
        return [list(futures_options.HEADER)] + rows

    return _cached("futopt", (_freeze([names, expiries, marks]), d, r, mode), compute)


@xw.func
def PosFutContracts(base_date, repo) -> List[list]:
    """
    長期国債先物の限月ごとの1枚あたりのデルタの材料 [Contract, Delivery, Futures, CTD, CF, dP, d2P, Message]
    (見出し行 + 2行。基準日の翌営業日の期近とその次、基準日の引け。engine/position/futures.py の contract_rows)。
    1枚あたりのデルタ(百万円/bp)= dP / CF はシートの式(PositionのA42、先物のMoveのbpへの換算)。
    CTDは基準日のネットベーシス最小の銘柄(先物オプションと同じ決め方、日中は選び直さない)。repo: レポ(%、SetupのJ7)。
    """
    d = _base_date(base_date)
    r = _optional_number(repo, "Repo")

    def compute():
        with udf_common._historical_store() as store:
            return [list(futures.CONTRACT_HEADER)] + futures.contract_rows(store, d, r)

    return _cached("futcontracts", (d, r), compute)


@xw.func
@xw.arg("names", ndim=1)
@xw.arg("maturities", ndim=1)
def PosFutRisk(names, maturities, base_date, repo) -> List[list]:
    """
    長期国債先物(Raw_JGBのInsTypeが債券先物の行)の行ごとの [Contract, Delivery, Last trade, Futures, CTD, CF, dP, d2P, Message]
    (基準日の引け、額面100円あたり。engine/position/futures.py)。names・maturities: Raw_JGBの Name・Maturity(受渡日)の列
    (同じ行数。FutシートがInsTypeで絞って渡す)。repo: レポ(%)。Nameが空欄の行は空欄。枚数・百万円への換算はシートの数式。
    """
    d = _base_date(base_date)
    r = _optional_number(repo, "Repo")
    names, maturities = _column(names), _column(maturities)
    if len(names) != len(maturities):
        raise ValueError(f"NameとMaturityの行数が違います({len(names)}・{len(maturities)}行)")
    dates = [_to_date(m) if not _is_blank(m) else None for m in maturities]

    def compute():
        with udf_common._historical_store() as store:
            return [list(futures.HEADER)] + futures.risk_rows(store, names, dates, d, r)

    return _cached("fut", (_freeze([names, maturities]), d, r), compute)


@xw.func
@xw.arg("types", ndim=1)
@xw.arg("forwards", ndim=1)
@xw.arg("strikes", ndim=1)
@xw.arg("price_vols", ndim=1)
@xw.arg("terms", ndim=1)
def PosBondOptGreeks(types, forwards, strikes, price_vols, terms) -> List[list]:
    """現物オプションの行ごとの [Premium, Delta, Gamma, Vega, Theta, Message](額面100円あたり、Black式・割引なし)。
    Vega: 価格ボラ1%あたり。Theta: 1営業日。引数は同じ行数の列(Call/Put・先渡clean・ストライク・価格ボラ(%)・T)。"""
    return bond_options.greeks_rows(types, forwards, strikes, price_vols, terms)


@xw.func
@xw.arg("codes", ndim=1)
@xw.arg("expiries", ndim=1)
@xw.arg("vegas", ndim=1)
@xw.arg("expiry_labels", ndim=1)
@xw.arg("tail_labels", ndim=1)
def PosBondVegaGrid(codes, expiries, vegas, expiry_labels, tail_labels, time_decay, base_date) -> List[list]:
    """ボンドのベガ(現物オプション・国債先物オプション)を、行=expiry_labels × 列=tail_labels のベガの格子に
    振り分けた合計(百万円 / 暦日ベースのvol 1bp。engine/position/bond_vega.py)。
    codes・expiries・vegas: 行ごとの原資産の銘柄(先物オプションはCTD)・オプションの満期・ベガ(百万円 / 補間した
    スワップションのvol 1bp、営業日ベース。満期が近い行・Expiredの行は空欄にして渡す)。
    格子の点への分け方は、基準日のDBのvolから補間したときの点ごとの微分(現物オプションのボラと同じ補間)。
    time_decay: ControlのTime decay。どの行も載らないマスは空欄。"""
    mode = parse_mode(time_decay)
    d = _base_date(base_date)
    codes, expiries, vegas = (_column(v) for v in (codes, expiries, vegas))
    if not (len(codes) == len(expiries) == len(vegas)):
        raise ValueError(f"銘柄・満期・ベガの行数が違います({len(codes)}・{len(expiries)}・{len(vegas)}行)")

    def compute():
        with udf_common._historical_store() as store:
            maturities, used = [], []
            for i, (code, v) in enumerate(zip(codes, vegas), start=1):
                if _is_blank(v) or _is_blank(code):  # 空欄の行(満期が近い・Expired・計算できなかった行)は飛ばす
                    maturities.append(None)
                    used.append("")
                    continue
                info = store.jgb_bond(str(code).strip().upper())
                if info is None:
                    raise ValueError(f"{i}行目: 銘柄 {code} がDBにありません")
                maturities.append(info.maturity)
                used.append(v)
            rows = swaption.close_vol_rows_in_mode(_vol_rows(store, d), d, mode)
        return bond_vega.grid(rows, d, expiries, maturities, used, _labels(expiry_labels), _labels(tail_labels), mode)

    return _cached("bondvega", (_freeze([codes, expiries, vegas]), d, mode,
                                _labels(expiry_labels), _labels(tail_labels)), compute)


@xw.func
@xw.arg("starts", ndim=1)
@xw.arg("ends", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosSwaptionRates(starts, ends, real_time_range, valuation_date) -> List[list]:
    """スワップションの行ごとの [Fwd rate (%), Rec delta / mn, Message](見出し行つき。engine/position/swaptions.py)。
    原資産のフォワードスワップ(EffectiveDate〜EndDate、標準のOIS)の valuation_date のカーブでのパーレートと、
    想定元本1百万円の固定受けのデルタの合計(百万円/bp)。引けは BaseDate、今は TradeDate(ライブ)を渡す。
    開始日・終了日が空欄の行は空欄。"""
    s, e = swaptions.optional(starts), swaptions.optional(ends)
    if len(s) != len(e):
        raise ValueError(f"EffectiveDateとEndDateの行数が違います({len(s)}行と{len(e)}行)")
    curves = udf_common._market(real_time_range, valuation_date)
    return _cached("swaption_rates", (_freeze([s, e]), curves.snapshot), lambda: [
        list(swaptions.RATE_HEADER)] + swaptions.rate_rows(curves, s, e))


@xw.func
@xw.arg("starts", ndim=1)
@xw.arg("ends", ndim=1)
@xw.arg("deltas", ndim=1)
@xw.arg("gammas", ndim=1)
@xw.arg("pillars", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosSwaptionGrid(starts, ends, deltas, gammas, pillars, real_time_range, base_date) -> List[list]:
    """Closeから外すスワップションの会社のデルタ・ガンマ(行ごとの値、外さない行は空欄)を、原資産のフォワード
    スワップ(基準日のカーブ)のピラーごとのデルタの形で分けた見出し行 [Delta, Gamma] + pillarsの並びの行
    (単位は渡した値のまま)。docs/position.md の「満期が近いオプション」。"""
    d = _base_date(base_date)
    labels = _labels(pillars)
    cols = [swaptions.optional(v) for v in (starts, ends, deltas, gammas)]
    if len({len(c) for c in cols}) != 1:
        raise ValueError("EffectiveDate・EndDate・Delta・Gammaの行数が違います")

    def compute():
        split = swaptions.pillar_split(udf_common._market(real_time_range, d), *cols)
        dl = {k: v[0] for k, v in split.items()}
        gm = {k: v[1] for k, v in split.items()}
        return [list(swaptions.GRID_HEADER)] + [list(r) for r in zip(_deltas_row(dl, labels), _deltas_row(gm, labels))]

    return _cached("swaption_grid", (_freeze(cols), labels, _freeze(real_time_range), d), compute)


@xw.func
@xw.arg("starts", ndim=1)
@xw.arg("ends", ndim=1)
@xw.arg("pillars", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosSwaptionPillarDeltas(starts, ends, pillars, real_time_range, base_date) -> List[list]:
    """スワップションの行ごとの、原資産のフォワードスワップ(EffectiveDate〜EndDate、標準のOIS、基準日のカーブ)の
    想定元本1百万円・固定受けのピラーごとのデルタ(百万円/bp)。見出し行 = pillars、行 = 入力と同じ並び。
    行使されたときのデルタ(満期が近いもののITMの判定はメインのシート)を、シートで 想定元本 × Payer/Receiver ×
    売買の符号 を掛けてピラーに分けるのに使う。開始日・終了日が空欄の行は空欄、エラーの行は先頭の列にメッセージ。
    並びに無いテナーは長さがそれ以上で一番短いピラーにまとめる(engine/position/pillars.py)。"""
    d = _base_date(base_date)
    labels = _labels(pillars)
    s, e = swaptions.optional(starts), swaptions.optional(ends)
    if len(s) != len(e):
        raise ValueError(f"EffectiveDateとEndDateの行数が違います({len(s)}行と{len(e)}行)")

    def compute():
        out: List[list] = [list(labels)]
        for row in swaptions.unit_deltas(udf_common._market(real_time_range, d), s, e):
            if row is None:
                out.append(_blank_row(len(labels)))
            elif isinstance(row, Exception):
                out.append([str(row)] + _blank_row(len(labels) - 1))
            else:
                out.append(_deltas_row(row, labels))
        return out

    return _cached("swaption_pillar_deltas", (_freeze([s, e]), labels, _freeze(real_time_range), d), compute)


@xw.func
@xw.arg("codes", ndim=1)
@xw.arg("real_time_range", ndim=2)
@xw.arg("pillars", ndim=1)
def PosBondOptPillars(codes, real_time_range, base_date, pillars=None) -> List[list]:
    """現物オプションの行ごとの [Pillar, dP, d2P](見出し行つき)。原資産の銘柄を載せるピラーと、額面100円あたりの
    複利1bpの単価の変化・2階(基準日のDB、PosBondRiskGridと同じ値)。Expiryシートの行使されたときのデルタ・
    ストライクまでの距離(bp)に使う。銘柄が空欄の行は空欄、エラーの行はPillarの列にメッセージ。
    pillars: グリッドのピラーの並び(省略可)。渡すと、並びに無いテナー(4M等)を長さがそれ以上で一番短いピラーに
    まとめた名前にする(engine/position/pillars.py)。省略するとカーブのテナーのまま。"""
    d = _base_date(base_date)
    code_column = _column(codes)
    labels = _labels(pillars)

    def compute():
        curves = udf_common._market(real_time_range, d)
        with udf_common._historical_store() as store:
            rows = bond_options.row_pillars(curves, store, code_column)
        if labels:
            rows = [[grid_pillars.display_label(r[0], labels)] + r[1:] if r[1] != "" else r for r in rows]
        return [list(bond_options.ROW_PILLAR_HEADER)] + rows

    return _cached("pillars", (_freeze([code_column]), labels, _freeze(real_time_range), d), compute)


@xw.func
@xw.arg("codes", ndim=1)
@xw.arg("faces", ndim=1)
@xw.arg("price_gammas", ndim=1)
@xw.arg("pillars", ndim=1)
@xw.arg("real_time_range", ndim=2)
@xw.arg("thetas", ndim=1)
def PosBondRiskGrid(codes, faces, price_gammas, pillars, real_time_range, base_date, thetas=None) -> List[list]:
    """銘柄ごとのデルタ換算の額面(百万円)・価格のガンマ × 額面・セータ(百万円/日)を、基準日のDBのカーブで
    ピラーに分けた見出し行 [Delta, Gamma, Theta] + pillarsの並びの行(百万円/bp、百万円/bp²、百万円/営業日)。
    価格のガンマ・セータが空欄なら0(現物)。セータは原資産の銘柄のピラーに載せる(デルタと同じ)。
    real_time_range: カーブに使うピラーのフラグの範囲(Positionシートと同じ)。DBに無い銘柄はエラーにする。"""
    d = _base_date(base_date)
    labels = _labels(pillars)
    theta_column = list(thetas or [])

    def compute():
        curves = udf_common._market(real_time_range, d)
        with udf_common._historical_store() as store:
            r = bond_options.pillar_risk(curves, store, codes, faces, price_gammas, theta_column)
        if r.errors:
            raise ValueError(" / ".join(r.errors))
        return [list(BOND_RISK_HEADER)] + [list(row) for row in zip(
            _deltas_row(r.deltas, labels), _deltas_row(r.gammas, labels), _deltas_row(r.thetas, labels))]

    return _cached("grid", (_freeze([codes, faces, price_gammas, theta_column]), labels, _freeze(real_time_range), d),
                   compute)


# ---- 下段のマーケットの枠(ASW・Fwd。docs/position.md の「マーケットの枠」) ----

def _asw_convention(value) -> str:
    conv = str(value).strip().upper()
    if conv not in market_view.asw.MMS_CONVENTIONS:
        raise ValueError(f"PA/SAのどちらかを指定してください: {value!r}")
    return conv


@xw.func
@xw.arg("codes", ndim=1)
@xw.arg("maturities", ndim=1)
@xw.arg("coupons", ndim=1)
@xw.arg("yields", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosAswRates(codes, maturities, coupons, yields, real_time_range, convention, valuation_date) -> List[list]:
    """カレント等の行ごとの見出し行 [Compound (%), MMS (%), ASW (bp), Message]。ASW = 現物の複利 − MMS
    (engine/position/market_view.py、定義は朝バッチの asw_quotes と同じ)。
    codes・maturities・coupons: フィード("jgb")の銘柄コード・償還日・利率(%)。yields: 使う単利(%、上書きを反映した値)。
    real_time_range: フラグ/Ticker/Value のカーブの範囲。valuation_date: 評価日(TradeDate。今日ならライブのカーブ)。
    convention: MMSの固定側の頻度(PA/SA)。銘柄コードが空欄の行は空欄、計算できない行はMessageに理由。"""
    conv = _asw_convention(convention)
    cols = [list(v or []) for v in (codes, maturities, coupons, yields)]
    if len({len(c) for c in cols}) != 1:
        raise ValueError("銘柄コード・償還日・利率・単利の行数が違います")
    rows = [[c, _to_date(m), _optional_number(cp, "利率"), _optional_number(y, "単利")] for c, m, cp, y in zip(*cols)]
    d = udf_common._required_date(valuation_date)

    def compute():
        return [list(market_view.ASW_HEADER)] + market_view.asw_rows(
            lambda: udf_common._market(real_time_range, d).base, rows, conv)

    return _cached("asw_rates", (_freeze(rows), conv, _freeze(real_time_range), d), compute)


@xw.func
@xw.arg("codes", ndim=1)
def PosCloseAsw(codes, convention, base_date) -> List[list]:
    """銘柄コード(JB380の形)ごとの基準日の引けのASW(bp、DBの asw_quotes。朝バッチが計算した値)の縦1列。
    空欄の行・DBにその日の値が無い銘柄は空欄。"""
    conv = _asw_convention(convention)
    d = _base_date(base_date)
    out = []
    with udf_common._historical_store() as store:
        for code in list(codes or []):
            if _is_blank(code):
                out.append([""])
                continue
            q = store.asw_quotes_for(market_view.bond_code(code), d, d).get(d)
            out.append([""] if q is None else [(q.pa if conv == "PA" else q.sa) * 100.0])
    return out


@xw.func
@xw.arg("labels", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PosForwardRates(labels, real_time_range, valuation_date, terms_date) -> List[list]:
    """Fwd(NyMy、例 1y1y)ごとのFwdスワップレート(%、labelsと同じ並びの縦1列。空欄の行は空欄)。
    取引は terms_date(TradeDate)のスポット日+N年から M年の標準のOIS(分析ブックの FwdLive と同じ)。
    それを valuation_date のカーブで評価する: 今は TradeDate(ライブ)、引けは BaseDate と基準日のカーブの範囲
    (MarketのCloseCurve)を渡す(同じ取引なので差に1日分のロールダウンが入らない)。"""
    cells = list(labels or [])
    names = [market_view.label_name(v) for v in cells if not _is_blank(v)]
    if not names:
        raise ValueError("Fwdの銘柄を1つ以上入れてください(例 1y1y)")
    start = udf_common._required_date(terms_date, "取引の基準日(TradeDate)")
    market = udf_common._market(real_time_range, valuation_date).base
    rates = iter(market_view.forward_rates(market, names, start))
    return [[""] if _is_blank(v) else [next(rates)] for v in cells]
