"""
フィードのスワップションのボラを、ブックの残存期間の数え方(Controlシートの TimeDecay)で読むUDF。
BondOption・PositionSheet が再エクスポートする(各ブックの同名の.py)。

フィードは数え方に依らない満期までの標準偏差 σ√T を "vol_stdev" に書く(engine/common/live_feed.py)。
このUDFはそれをブックの数え方の日数で割り、フィードの "vol" と同じ形の行 [銘柄, RIC, ノーマルvol(bp/年), プレミアム]
にする。下流(ボラの格子の補間・確認用の行列)は "vol" と同じ読み方のまま、ブックの中のTと同じ日数のvolを使える
(docs/decisions.md の「満期までの残り」)。

  =SwaptionVolRows(IF($C$1="Fixed",LiveSnapshot("vol_stdev"),LiveQuotes("vol_stdev")),TimeDecay,TradeDate)

Continuous の今日は今の時刻で数えるので volatile。
"""

from typing import List

import xlwings as xw

from engine.common import udf_common
from engine.common.option.swaption.convert import vol_rows_from_stdev
from engine.common.option.term import parse_mode


@xw.func(volatile=True)
@xw.arg("rows", ndim=2)
def SwaptionVolRows(rows, time_decay, trade_date) -> List[list]:
    """
    "vol_stdev" の行 [銘柄, RIC, σ√T(bp), プレミアム] → [銘柄, RIC, 営業日ベースのノーマルvol(bp/年), プレミアム]。
    vol = σ√T / √(満期までの残りの営業日数) × √252。残りは time_decay(TimeDecay)で数える
    (engine/common/option/term.py。今日なら今の時刻、過去日はその日の引け)。
    rows: LiveQuotes("vol_stdev") / LiveSnapshot("vol_stdev")。読めていない(エラーの文字列が1つだけ)ならそのままエラー。
    """
    mode = parse_mode(time_decay)
    when = udf_common._valuation_moment(trade_date)
    table = [list(r) for r in (rows or []) if r is not None]
    if not table or len(table[0]) < 3:
        message = table[0][0] if table and table[0] else ""
        raise ValueError(f"フィードの σ√T(vol_stdev)を読めていません: {message}")
    return [["" if v is None else v for v in row] for row in vol_rows_from_stdev(table, when, mode)]
