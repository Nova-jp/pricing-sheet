"""
ASWシート用のUDF(JGB銘柄別ASWスプレッドのヒストリカル推移)と、ASWPricerシート用のUDF
(AswPricingTable。リアルタイムのカーブと引け値+スライドでASWを計算する。本体は table.py・pricer.py。
AswUnwindTable。約定済みのMMSのアンワインドPV。本体は unwind.py。
AswCloseTable。引け時点の複利とMMS。ライブのレートに依存させない。本体は close.py。
AswInvoiceTable。上の欄の長期国債先物のインボイススプレッド。本体は invoice.py)。

ASWはスワップのROLLING/FIXEDのような「基準日からの平行移動」が無く、銘柄コード
(bond_code)ごとに日付→値が決まっているだけ(Act/365、PA/SAの2コンベンション)。
値は DBの`asw_quotes`(朝バッチがその日のカーブと引け値から計算したもの。engine/common/asw.py)を
読むだけ(カーブは組まない)。DBを読むので評価日(TradeDate)を引数で受け取り、評価日より後の日付は返さない
(日付を入れ直したときに読み直され、過去の評価日ではその日に見えていた値になる。docs/decisions.md の「評価日」)。

Excel境界の型変換は`engine.common.udf_common`を`udf_common.xxx(...)`の形で呼ぶ
(名前のコピーはしない。理由はudf_common.pyのdocstring)。
"""

from typing import Dict, List, Optional

import xlwings as xw

from engine.common import reference_rate, udf_common
from engine.common.historical_store import AswRate
from engine.swap_pricing.asw import close, invoice, table, unwind

_CONVENTIONS = ("PA", "SA")
_MAX_LEGS = 3
_LEG_LABELS = ("A", "B", "C")


def _convention(value) -> str:
    conv = str(value).strip().upper()
    if conv not in _CONVENTIONS:
        raise ValueError(f"PA/SAのいずれかを指定してください: {value!r}")
    return conv


def _rate(q: Optional[AswRate], convention: str):
    if q is None:
        return ""
    return q.pa if convention == "PA" else q.sa


@xw.func
def AswHistoricalRate(bond_code, convention, from_date, to_date, trade_date) -> List[list]:
    """
    指定銘柄(bond_code)のASWスプレッド推移(Date/Rateの2列スピル配列、1行目は見出し)。

    convention: "PA"/"SA"(MMSの固定側の頻度。Act/365)。
    from_date/to_date: 計算する過去日の範囲(開始日の空欄=DBの最初から、終了日の空欄=評価日まで)。
    trade_date: 評価日(TradeDate、必須)。これより後の日付は返さない。
    """
    conv = _convention(convention)
    first, last = udf_common._history_range(from_date, to_date, trade_date)
    with udf_common._historical_store() as store:
        quotes = store.asw_quotes_for(str(bond_code).strip(), first, last)
    rows = [["Date", "Rate"]]
    rows += [[d, _rate(quotes[d], conv)] for d in sorted(quotes)]
    return rows


def _codes_from_range(bond_codes) -> List[Optional[str]]:
    """銘柄コード範囲(最大3行×1列)→ 脚ごとのbond_code。空行は脚なし(None)。"""
    rows = [list(r) if r is not None else [] for r in (bond_codes or [])]
    if len(rows) > _MAX_LEGS:
        raise ValueError(f"脚は最大{_MAX_LEGS}本(3行)までです: {len(rows)}行")
    codes: List[Optional[str]] = []
    for row in rows:
        value = row[0] if row else None
        codes.append(None if udf_common._is_blank(value) else str(value).strip())
    return codes


@xw.func
@xw.arg("bond_codes", ndim=2)
def AswHistoricalRates(bond_codes, convention, from_date, to_date, trade_date) -> List[list]:
    """
    最大3銘柄(カーブ・フライの各脚)のASWスプレッドを、同じ日付の並びで返す
    (Date/A/B/Cの4列スピル配列、1行目は見出し)。カーブ(B−A)・フライ(2B−A−C)の
    引き算はExcel側の数式で行う(ここでは各脚のASWスプレッドだけを計算する)。

    bond_codes: 最大3行×1列(銘柄コード)。空行は脚なしで、その列は空欄になる。
        脚が1本もなければ日付の列だけを返す。
    convention: "PA"/"SA"(全脚共通。カーブ・フライの計算が混在しないよう統一する)。
    from_date/to_date/trade_date: AswHistoricalRate と同じ(終了日の空欄・評価日より後は評価日まで)。
    """
    conv = _convention(convention)
    codes = _codes_from_range(bond_codes)
    active = [c for c in codes if c is not None]
    first, last = udf_common._history_range(from_date, to_date, trade_date)
    with udf_common._historical_store() as store:
        per_leg: Dict[str, Dict] = {c: store.asw_quotes_for(c, first, last) for c in active}
    all_dates = sorted(set().union(*per_leg.values())) if per_leg else []
    rows = [["Date", *_LEG_LABELS]]
    for d in all_dates:
        row = [d]
        for code in codes + [None] * (_MAX_LEGS - len(codes)):
            row.append(_rate(per_leg[code].get(d), conv) if code is not None else "")
        rows.append(row)
    return rows


@xw.func
@xw.arg("asw_table", ndim=2)
@xw.arg("real_time_range", ndim=2)
def AswPricingTable(asw_table, real_time_range, valuation_date=None) -> List[list]:
    """
    ASWPricer表の全行の coupon・maturity・close・close date・simple yield・settle・price・compound yield・
    start date・end date・swap rate(MMS)・par-par asw(bp)・adj_notional・bond bpv(額面1億円、円/bp)・
    hedge ratio(デルタニュートラルのMMSの想定元本/現物の額面)・ref tenor・ref rate(償還日に一番近い1Y以上の年限の
    スポットのスワップとカーブに使ったそのレート、%。engine/common/reference_rate.py)・message を1回で返す
    (1行目は見出し、以降は入力の行と同じ並び。計算は銘柄(bond)が入っている行だけ。詳細はasw/table.py)。
    ASW(bp) = (compound yield − swap rate)×100 はシートの式で計算する。

    asw_table: 見出し行から最終行まで、入力の列だけ(出力の列を含めると循環参照になる)。列は見出し名で探す
        (bond, slide, yield override, delta, start, fix freq, fix dcf, float freq, roll conv, pay/rec)。
    real_time_range: PricingTableと同じ(そのシートの TAKE(カーブ用の範囲#,,3))。
    """
    curves = udf_common._market(real_time_range, valuation_date)
    with udf_common._historical_store() as store:
        return table.price_table(asw_table, curves, store)


@xw.func
@xw.arg("unwind_table", ndim=2)
@xw.arg("real_time_range", ndim=2)
def AswUnwindTable(unwind_table, real_time_range, valuation_date=None) -> List[list]:
    """
    約定済みのMMSのアンワインドの unwind start・unwind end(休日調整後の起算日・満期日)・unwind pv(円、評価日時点。
    pricing表のPVと同じ計算)・unwind message を1回で返す(1行目は見出し、以降は入力の行と同じ並び。
    計算は約定の入力がそろった行だけ。詳細はasw/unwind.py)。

    unwind_table: 見出し行から最終行まで。列は見出し名で探し、末尾の単位「 (100M)」等は無視する
        (maturity, fix freq, fix dcf, float freq, roll conv, pay/rec, trade start, traded MMS rate,
        swap notional used(億円))。maturityはAswPricingTableが返した償還日のセル。
        このUDFの出力の列を含めると循環参照になる。
    real_time_range: AswPricingTableと同じ(そのシートの TAKE(カーブ用の範囲#,,3))。
    """
    return unwind.price_table(unwind_table, udf_common._market(real_time_range, valuation_date))


@xw.func
@xw.arg("close_table", ndim=2)
def AswCloseTable(close_table, valuation_date=None) -> List[list]:
    """
    ASWPricer表の全行の引け時点の close compound yield(引け日のスポット受渡T+1の複利)・close swap rate
    (引け日のスポットT+2〜償還日のMMS、DBの引け日のカーブ)・close message を1回で返す
    (1行目は見出し、以降は入力の行と同じ並び。計算は銘柄(bond)が入っている行だけ。詳細はasw/close.py)。
    引けのASW(bp) = (close compound yield − close swap rate)×100 と今のASWとの差はシートの式で計算する。

    ライブのレートの範囲は引数に取らない(非volatile。Shift+F9でライブのレートが動いても計算し直さない)。
    close_table: 見出し行から最終行まで。列は見出し名で探す(bond, fix freq, fix dcf, float freq, roll conv)。
        このUDFの出力の列を含めると循環参照になる。
    valuation_date: 評価日(必須。空欄・未来日はエラー)。その日以前で直近の引け値を使う。
    """
    with udf_common._historical_store() as store:
        return close.price_table(close_table, udf_common._required_date(valuation_date), store)


@xw.func
@xw.arg("invoice_table", ndim=2)
@xw.arg("real_time_range", ndim=2)
def AswInvoiceTable(invoice_table, real_time_range, valuation_date=None) -> List[list]:
    """
    ASWPricerの上の欄の、長期国債先物のインボイススプレッドの材料を1回で返す(1行目は見出し、以降は入力の行と同じ並び。
    計算は contract が入っている行だけ。定義は engine/common/invoice_spread.py、流れは asw/invoice.py)。
      contract month・delivery(受渡日)・ctd・coupon・maturity・cf・invoice price(先物価格×CF)・
      implied yield(CTDの先物インプライド複利、%)・swap start・swap end・mms pa・mms sa(フォワードMMS、%)・
      repo(CTDの選択に使ったレポ、%)・net basis(CTDのネットベーシス、円)・
      close date・close settle・close ctd・close implied yield・close mms pa・close mms sa(朝バッチのDBの引け)・
      ref tenor・ref rate(CTDの償還日に一番近い1Y以上の年限のスポットのスワップとそのレート、%)・
      ref close(同じテナーの評価日以前で直近のDBの引け、%)・message
    インボイススプレッド(bp)= (implied yield − mms)×100 と引けとの差、ref rate の引けからの差はシートの式で計算する。

    invoice_table: 見出し行から最終行まで、入力の列だけ(出力の列を含めると循環参照になる)。列は見出し名で探す
        (contract, futures price, lseg delivery, ctd override, repo override)。contract は C1・C2(評価日の期近・期先)
        か限月(2026-12)。futures price は必須(フィードのミッド等をシートの式で入れる)。
    real_time_range: AswPricingTableと同じ(そのシートの TAKE(カーブ用の範囲#,,3))。
    """
    curves = udf_common._market(real_time_range, valuation_date)
    with udf_common._historical_store() as store:
        return invoice.price_table(
            invoice_table, curves.base, store, lambda maturity: reference_rate.for_curves(curves, maturity),
        )
