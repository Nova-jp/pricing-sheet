"""
スワップション(会社のファイルのRaw_Swaption)のうち満期が近いものを、Positionの`Near in close`に分ける。

会社のファイルのスワップションは、デルタ・ガンマ・セータ・ベガが約定ごとに1つの値(円。売買の符号が掛かった
その約定のポジションの値、デルタの向きはRaw_IRと同じ。2026-12-06、ユーザー確認)で入り、同じ約定のリスクが
会社のSwapのデルタ(Raw_IR)とベガ(Raw_IRVOL)にも入っている。満期が近いものは、その値をResidual・Gammaから引く。

■ ピラーへの分け方(2026-12-06、ユーザーと決定)
  会社のデルタはテナー別に分かれていないので、原資産のフォワードスワップ(EffectiveDate〜EndDate、標準のOIS、
  基準日のカーブ)のピラーごとのデルタ(risk.bucketed_deltas。日中の取引と同じバンプ)の形で分ける:
    w_p = スワップのピラーpのデルタ / スワップのデルタの合計、 外すデルタ_p = 会社のデルタ × w_p
  ガンマも同じ割合 w_p で分ける(合計は会社のガンマ)。Swapのガンマはこれだけ(満期が近い分・近くない分とも)で、会社の
  gamma_derivative_base(ふつうのスワップのコンベクシティを含む)は使わない(2026-12-21、ユーザー指示)。開始日のピラーに逆の符号、終了日のピラーに大きく載る。

■ 原資産のレート(満期が近い行のストライクまでの距離)
  フォワードスワップのパーレート(%)を、引け(基準日のカーブ)と今(取引日のカーブ = ライブ)で出す。
  行使されたときのスワップのデルタは、想定元本1百万円の固定受けのデルタの合計(百万円/bp、シートで想定元本・
  Payer/Receiver・売買の符号を掛ける)。
"""

from datetime import date
from typing import Dict, List, Optional, Sequence

from engine.common.market import CurveSet
from engine.common.risk import bucketed_deltas
from engine.common.udf_common import _is_blank, _to_date
from engine.position import trades

RATE_HEADER = ["Fwd rate (%)", "Rec delta / mn", "Message"]
GRID_HEADER = ["Delta", "Gamma"]


def _unit_params(curves: CurveSet, start: date, end: date):
    """想定元本1(百万円)・固定受け・パーの原資産のスワップ。"""
    return trades.trade_params(curves, trades.Trade(start, end, 1.0, "REC"))


def _dates(start, end):
    s, e = _to_date(start), _to_date(end)
    if s is None or e is None:
        raise ValueError("EffectiveDate・EndDateを日付で入れてください")
    if e <= s:
        raise ValueError(f"EndDate({e})がEffectiveDate({s})より前です")
    return s, e


def rate_rows(curves: CurveSet, starts: Sequence, ends: Sequence) -> List[list]:
    """行ごとの [フォワードスワップのパーレート(%), 想定元本1百万円の固定受けのデルタの合計(百万円/bp), message]。
    開始日・終了日が空欄の行は空欄。エラーの行はmessageに理由。"""
    rows: List[list] = []
    jobs = []
    for i, (s, e) in enumerate(zip(starts, ends)):
        if _is_blank(s) and _is_blank(e):
            rows.append(["", "", ""])
            continue
        try:
            p = _unit_params(curves, *_dates(s, e))
            rows.append([p.fix_rate, None, ""])  # パーで組んだ固定金利 = フォワードのパーレート(%)
            jobs.append((i, p))
        except Exception as ex:  # 行ごとにメッセージを出して他の行は続ける
            rows.append(["", "", str(ex)])
    for (i, _), deltas in zip(jobs, bucketed_deltas(curves, [p for _, p in jobs]) if jobs else []):
        rows[i][1] = sum(deltas.values())
    return rows


def unit_deltas(curves: CurveSet, starts: Sequence, ends: Sequence) -> List[object]:
    """行ごとの、想定元本1百万円・固定受けの原資産のスワップのピラーごとのデルタ {カーブのラベル: 百万円/bp}。
    開始日・終了日が空欄の行はNone、エラーの行は例外オブジェクト。"""
    out: List[object] = []
    jobs = []
    for i, (s, e) in enumerate(zip(starts, ends)):
        if _is_blank(s) and _is_blank(e):
            out.append(None)
            continue
        try:
            jobs.append((i, _unit_params(curves, *_dates(s, e))))
            out.append(None)
        except Exception as ex:  # 行ごとにメッセージを出して他の行は続ける
            out.append(ex)
    for (i, _), deltas in zip(jobs, bucketed_deltas(curves, [p for _, p in jobs]) if jobs else []):
        out[i] = dict(deltas)
    return out


def pillar_split(curves: CurveSet, starts: Sequence, ends: Sequence, deltas: Sequence,
                 gammas: Sequence) -> Dict[str, List[float]]:
    """デルタが入った行(空欄は飛ばす)の会社のデルタ・ガンマを、原資産のスワップの形でピラーに分けて
    足したもの(カーブのラベル(小文字)→ [デルタ, ガンマ]、単位は渡した値のまま)。エラーはValueError(行番号つき)。"""
    jobs = []
    for i, (s, e, d, g) in enumerate(zip(starts, ends, deltas, gammas)):
        if _is_blank(d):
            continue
        try:
            dv = float(d)
            gv = 0.0 if _is_blank(g) else float(g)
            jobs.append((dv, gv, _unit_params(curves, *_dates(s, e))))
        except Exception as ex:
            raise ValueError(f"{i + 1}行目: {ex}") from None
    out: Dict[str, List[float]] = {}
    unit = bucketed_deltas(curves, [p for _, _, p in jobs]) if jobs else []
    for (dv, gv, _), shape in zip(jobs, unit):
        total = sum(shape.values())
        if total == 0:
            raise ValueError("原資産のスワップのデルタが0なので、ピラーに分けられません")
        for k, v in shape.items():
            acc = out.setdefault(k, [0.0, 0.0])
            acc[0] += dv * v / total
            acc[1] += gv * v / total
    return out


def optional(values: Optional[Sequence]) -> list:
    if values is None:
        return []
    return list(values) if isinstance(values, (list, tuple)) else [values]
