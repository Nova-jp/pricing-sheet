"""
日本の祝日の一覧(Holidaysシート)。WORKDAY・NETWORKDAYSに渡す名前`Holidays`の元で、BondOption.xlsm・FutOption.xlsmの
同名の.pyが再エクスポートする(ブックのパッケージ同士を参照させないため、共有の層に置く)。
"""

import datetime
from typing import List

import QuantLib as ql
import xlwings as xw

from engine.common import udf_common
from engine.common.conventions import CALENDAR


def _date(value, name: str) -> datetime.date:
    d = udf_common._to_date(value)
    if d is None:
        raise ValueError(f"{name}は日付です: {value!r}")
    return d


@xw.func
def JapanHolidays(start_date, end_date) -> List[list]:
    """start_date〜end_date の日本の祝日(土日に当たるものは除く、ql.Japan())を縦に並べる。結果は暦だけで決まる。
    引数名に end は使えない(VBAの予約語 End と衝突し、xlwingsのラッパーがコンパイルできない)。"""
    first, last = _date(start_date, "開始日"), _date(end_date, "終了日")
    if last < first:
        raise ValueError(f"終了日 {last} が開始日 {first} より前です")
    days = ql.Calendar.holidayList(CALENDAR, ql.Date.from_date(first), ql.Date.from_date(last), False)
    return [[d.to_date()] for d in days] or [[""]]
