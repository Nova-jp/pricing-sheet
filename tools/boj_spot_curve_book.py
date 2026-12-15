"""
配布用の単独ブック BojSpotCurve.xlsx(Excelの数式だけで動く。Python・LSEG・VBA・UDFなし)を作る・確かめる。

    python -m tools.boj_spot_curve_book build    # 直下に BojSpotCurve.xlsx を作る(Excelを別プロセスで起動)
    python -m tools.boj_spot_curve_book verify   # ブックに入力を入れて計算させ、QuantLib(engine/boj/spot_curve.py)と突き合わせる

組み方・日付の決まりは engine/boj/spot_curve.py(参照実装。QuantLibの評価で入力が戻ることは
tests/test_boj_spot_curve.py が確かめる)。ブックはその式をExcelの数式(LET・LAMBDA・スピル)で書いたもの。
構成と判断は docs/boj_spot_curve.md。ブックの構成を変えたら、このスクリプトで作り直してから
python -m tools.template で雛形を作る(ブックを手で直したら、このスクリプトにも反映する)。
"""

import argparse
import math
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
BOOK = "BojSpotCurve.xlsx"

# --- 配置(行・列を変えたら tools/template.py の RECEIVE_AREAS も直す) ---
TRADE_CELL, SPOT_CELL = "C5", "C6"
MEET_HEAD, MEET_FIRST, MEET_ROWS = 9, 10, 20       # 会合スワップの表 B:J
QUOTE_HEAD, QUOTE_FIRST, QUOTE_ROWS = 32, 33, 10   # フォワード等の表 B:J
OUT_HEAD, OUT_FIRST = 9, 10                        # スポットの表 M:S
CALC_MEET_FIRST = 3                                # Calc: 会合の節目(1会合2行)
CALC_QUOTE_FIRST = CALC_MEET_FIRST + 2 * MEET_ROWS  # Calc: フォワード等の節目(1行ずつ)
CALC_LAST = CALC_QUOTE_FIRST + QUOTE_ROWS - 1
CHART_ROWS = 2 * (CALC_LAST - 1) + 10
HOLIDAY_FROM, HOLIDAY_TO = date(2025, 1, 1), date(2040, 12, 31)
SCHEDULE_ROWS = 80

DEFAULT_QUOTES = [("1y1y", 12, 12), ("2y1y", 24, 12), ("3y1y", 36, 12)]
# 会合の決定日(日銀公表の日程。LSEGの会合スワップの満期日と一致を確認済み: tests/test_meeting_curve.py)
SCHEDULE = [date.fromisoformat(x) for x in (
    "2026-10-30", "2026-12-18", "2027-01-22", "2027-03-18", "2027-04-28", "2027-06-11",
    "2027-07-22", "2027-09-22", "2027-10-29", "2027-12-17",
)]

STATUS_USED, STATUS_INSIDE, STATUS_NOT_SOLVABLE = "Used", "Inside curve (not used)", "Not solvable (not used)"

NAMES = {
    "Holidays": f"=Holidays!$A$2:$A${2 + 400}",
    "MeetingDates": f"=Schedule!$A$2:$A${1 + SCHEDULE_ROWS}",
    "TradeDate": f"=Curve!${TRADE_CELL[0]}${TRADE_CELL[1:]}",
    "SpotDate": f"=Curve!${SPOT_CELL[0]}${SPOT_CELL[1:]}",
    # 修正翌営業日(東京の休日・土日)
    "MFADJ": "=LAMBDA(d,LET(f,WORKDAY.INTL(d-1,1,1,Holidays),"
             "IF(MONTH(f)<>MONTH(d),WORKDAY.INTL(d+1,-1,1,Holidays),f)))",
    # 節目の ln DF を日数で線形補間(節目の間はフォワード一定)。範囲外は #N/A
    # (LET・LAMBDAの名前にセル参照と同じ形(d1・l1等)とr・cは使えない)
    "LNINTERP": "=LAMBDA(x,ds,ls,LET(n,ROWS(ds),IF(OR(x<INDEX(ds,1),x>INDEX(ds,n)),NA(),"
                "LET(i,XMATCH(x,ds,-1),da,INDEX(ds,i),la,INDEX(ls,i),"
                "IF(x=da,la,LET(db,INDEX(ds,i+1),lb,INDEX(ls,i+1),la+(lb-la)*(x-da)/(db-da)))))))",
    # 起算の月数・長さの月数 → 調整後の起算日と利払い日(年1回払い、最後は満期。QuantLibのMakeOISと同じ)
    "QDATES": "=LAMBDA(sm,lm,LET(u,EDATE(SpotDate,sm),n,ROUNDUP(lm/12,0),"
              "VSTACK(MFADJ(u),MAP(SEQUENCE(n),LAMBDA(k,MFADJ(EDATE(u,MIN(12*k,lm))))))))",
    "NodeDates": "=INDEX(Calc!$F$2#,0,1)",
    "NodeLn": "=INDEX(Calc!$F$2#,0,2)",
    "LNDF": "=LAMBDA(x,LNINTERP(x,NodeDates,NodeLn))",
    # 年1回払いのOISのパーレート(%)
    "PAR": "=LAMBDA(sm,lm,LET(ds,QDATES(sm,lm),n,ROWS(ds),dfs,EXP(MAP(ds,LAMBDA(x,LNDF(x)))),"
           "taus,(DROP(ds,1)-DROP(ds,-1))/365,(INDEX(dfs,1)-INDEX(dfs,n))/SUM(taus*DROP(dfs,1))*100))",
}


def _serial(d: date) -> int:
    return (d - date(1899, 12, 30)).days


def _date(serial) -> Optional[date]:
    return None if serial in (None, "") else date(1899, 12, 30) + timedelta(days=int(serial))


def _rgb(r: int, g: int, b: int) -> int:
    return r + g * 256 + b * 65536


INPUT_FILL = _rgb(255, 242, 204)
HEAD_FILL = _rgb(221, 235, 247)


def _quote_node_formula(row: int) -> str:
    """Calcのフォワード等の節目の行(A:Cにスピル: 節目の日付・ln DF・状態)。"""
    k = row - CALC_QUOTE_FIRST + 1
    dates_above, logs_above = f"$A$2:$A${row - 1}", f"$B$2:$B${row - 1}"  # この行より上の節目
    return (
        f"=LET(q,$H$2#,IF(OR(INDEX(q,1,1)=\"\",{k}>ROWS(q)),HSTACK(\"\",\"\",\"\"),"
        f"LET(sm,INDEX(q,{k},2),lm,INDEX(q,{k},3),rt,INDEX(q,{k},4)/100,"
        f"ds,FILTER({dates_above},{dates_above}<>\"\"),ls,FILTER({logs_above},{dates_above}<>\"\"),"
        f"n,ROWS(ds),L,INDEX(ds,n),lL,INDEX(ls,n),qd,QDATES(sm,lm),m,ROWS(qd),S,INDEX(qd,1),E,INDEX(qd,m),"
        f"IF(E<=L,HSTACK(\"\",\"\",\"{STATUS_INSIDE}\"),"
        f"IF(S>L,IF(m<>2,HSTACK(\"\",\"\",\"{STATUS_NOT_SOLVABLE}\"),"
        f"LET(t,(E-S)/365,f,LN(1+rt*t)/t,HSTACK(E,lL-f*(E-L)/365,\"{STATUS_USED}\"))),"
        f"IF(AND(m>2,INDEX(qd,MAX(1,m-1))>L),HSTACK(\"\",\"\",\"{STATUS_NOT_SOLVABLE}\"),"
        f"LET(dfS,EXP(LNINTERP(S,ds,ls)),cs,DROP(qd,1),taus,(cs-DROP(qd,-1))/365,"
        f"known,IF(m>2,SUM(DROP(taus,-1)*EXP(MAP(DROP(cs,-1),LAMBDA(x,LNINTERP(x,ds,ls))))),0),"
        f"HSTACK(E,LN((dfS-rt*known)/(1+rt*INDEX(taus,m-1))),\"{STATUS_USED}\"))))))))"
    )


def _open_excel():
    import win32com.client
    xl = win32com.client.DispatchEx("Excel.Application")
    xl.Visible = False
    xl.DisplayAlerts = False
    xl.ScreenUpdating = False
    return xl


def _with_excel(fn, *args):
    """別プロセスのExcelで fn(xl, *args) を実行して閉じる。fn の中の参照(ブック・セル)は fn を抜けた時点で
    手放してから Quit する(参照が残ったままPythonが終わると、Excelが数分残る)。"""
    import gc
    xl = _open_excel()
    try:
        return fn(xl, *args)
    finally:
        gc.collect()
        xl.Quit()
        del xl
        gc.collect()


def build(path: Path) -> None:
    if (path.parent / f"~${path.name}").exists():
        raise SystemExit(f"{path.name} がExcelで開かれています。閉じてから実行してください")
    _with_excel(_build_in, path)


def _build_in(xl, path: Path) -> None:
    from engine.boj.spot_curve import japan_holidays, output_tenors

    wb = xl.Workbooks.Add()
    xl.Calculation = -4135  # 手動(作り終えてから計算させる)
    while wb.Worksheets.Count > 1:
        wb.Worksheets(wb.Worksheets.Count).Delete()
    curve = wb.Worksheets(1)
    curve.Name = "Curve"
    calc = wb.Worksheets.Add(After=curve)
    calc.Name = "Calc"
    sched = wb.Worksheets.Add(After=calc)
    sched.Name = "Schedule"
    hol = wb.Worksheets.Add(After=sched)
    hol.Name = "Holidays"
    wb.Styles("Normal").Font.Name = "Noto Sans JP"
    wb.Styles("Normal").Font.Size = 10

    # --- Holidays / Schedule ---
    hol.Range("A1").Value = "Holiday"
    hol.Range("B1").Value = "Tokyo weekday holidays (QuantLib Japan calendar). Add new holidays at the end."
    hols = japan_holidays(HOLIDAY_FROM, HOLIDAY_TO)
    hol.Range(f"A2:A{1 + len(hols)}").Value = [[_serial(d)] for d in hols]
    hol.Range("A:A").NumberFormat = "yyyy-mm-dd"
    hol.Range("A:A").ColumnWidth = 12
    sched.Range("A1").Value = "BOJ decision date"
    sched.Range("B1").Value = "Second day of each BOJ meeting, ascending. Past dates are skipped automatically."
    sched.Range(f"A2:A{1 + len(SCHEDULE)}").Value = [[_serial(d)] for d in SCHEDULE]
    sched.Range(f"A2:A{1 + SCHEDULE_ROWS}").Interior.Color = INPUT_FILL
    sched.Range("A:A").NumberFormat = "yyyy-mm-dd"
    sched.Range("A:A").ColumnWidth = 16

    for name, refers in NAMES.items():
        if name in ("NodeDates", "NodeLn", "LNDF", "PAR"):
            continue
        wb.Names.Add(Name=name, RefersTo=refers)

    # --- Curve: 入力 ---
    curve.Range("B2").Value = "BOJ OIS spot curve (TONA)"
    curve.Range("B2").Font.Bold = True
    curve.Range("B2").Font.Size = 14
    curve.Range("B3").Value = ("Yellow cells are inputs. Beyond the meeting swaps, the overnight forward is flat between "
                               "nodes (step), so tenors between nodes (e.g. 18M) depend on that assumption.")
    curve.Range("B5").Value = "Trade date"
    curve.Range("B6").Value = "Spot date"
    curve.Range(TRADE_CELL).Interior.Color = INPUT_FILL
    curve.Range(SPOT_CELL).Formula2 = (
        f"=IF({TRADE_CELL}=\"\",\"\",WORKDAY.INTL(WORKDAY.INTL({TRADE_CELL}-1,1,1,Holidays),2,1,Holidays))")

    heads = ["Meeting", "Decision date", "Rate (%)", "Start", "End", "Days", "Used", "Curve rate (%)", "Diff (bp)"]
    curve.Range(f"B{MEET_HEAD}:J{MEET_HEAD}").Value = [heads]
    for i in range(MEET_ROWS):
        r = MEET_FIRST + i
        curve.Range(f"B{r}").Value = "RD" if i == 0 else f"M{i}"
        curve.Range(f"C{r}").Formula2 = f"=IF(SpotDate=\"\",\"\",IFERROR(INDEX(FILTER(MeetingDates,MeetingDates>SpotDate),{i + 1}),\"\"))"
        if i == 0:
            curve.Range(f"H{r}").Formula2 = f"=AND(SpotDate<>\"\",C{r}<>\"\",D{r}<>\"\",C{r}>SpotDate)"
            curve.Range(f"E{r}").Formula2 = f"=IF(H{r},SpotDate,\"\")"
        else:
            curve.Range(f"H{r}").Formula2 = f"=AND(H{r - 1},C{r}<>\"\",D{r}<>\"\",C{r}>C{r - 1})"
            curve.Range(f"E{r}").Formula2 = f"=IF(H{r},WORKDAY.INTL(C{r - 1},1,1,Holidays),\"\")"
        curve.Range(f"F{r}").Formula2 = f"=IF(H{r},C{r},\"\")"
        curve.Range(f"G{r}").Formula2 = f"=IF(H{r},F{r}-E{r},\"\")"
        curve.Range(f"I{r}").Formula2 = f"=IF(H{r},IFERROR((EXP(LNDF(E{r})-LNDF(F{r}))-1)/(G{r}/365)*100,\"\"),\"\")"
        curve.Range(f"J{r}").Formula2 = f"=IF(I{r}=\"\",\"\",(I{r}-D{r})*100)"
    meet_last = MEET_FIRST + MEET_ROWS - 1
    curve.Range(f"D{MEET_FIRST}:D{meet_last}").Interior.Color = INPUT_FILL

    heads = ["Quote", "Start (M)", "Length (M)", "Rate (%)", "Start date", "End date", "Status", "Curve rate (%)", "Diff (bp)"]
    curve.Range(f"B{QUOTE_HEAD - 1}").Value = ("Forwards and optional nodes: start/length in months from spot, "
                                               "annual payments. Leave the rate blank to skip a row.")
    curve.Range(f"B{QUOTE_HEAD}:J{QUOTE_HEAD}").Value = [heads]
    quote_last = QUOTE_FIRST + QUOTE_ROWS - 1
    for i in range(QUOTE_ROWS):
        q = QUOTE_FIRST + i
        if i < len(DEFAULT_QUOTES):
            label, sm, lm = DEFAULT_QUOTES[i]
            curve.Range(f"B{q}:D{q}").Value = [[label, sm, lm]]
        curve.Range(f"F{q}").Formula2 = f"=IF(OR(SpotDate=\"\",C{q}=\"\",D{q}=\"\"),\"\",MFADJ(EDATE(SpotDate,C{q})))"
        curve.Range(f"G{q}").Formula2 = f"=IF(F{q}=\"\",\"\",MFADJ(EDATE(EDATE(SpotDate,C{q}),D{q})))"
        curve.Range(f"H{q}").Formula2 = (
            f"=IF(OR(F{q}=\"\",E{q}=\"\"),\"\",IFERROR(XLOOKUP({i + 1},INDEX(Calc!$H$2#,0,1),"
            f"TAKE(Calc!$C${CALC_QUOTE_FIRST}:$C${CALC_LAST},ROWS(Calc!$H$2#))),\"\"))")
        curve.Range(f"I{q}").Formula2 = f"=IF(F{q}=\"\",\"\",IFERROR(PAR(C{q},D{q}),\"\"))"
        curve.Range(f"J{q}").Formula2 = f"=IF(OR(I{q}=\"\",E{q}=\"\"),\"\",(I{q}-E{q})*100)"
    curve.Range(f"E{QUOTE_FIRST}:E{quote_last}").Interior.Color = INPUT_FILL
    curve.Range(f"B{QUOTE_FIRST + len(DEFAULT_QUOTES)}:D{quote_last}").Interior.Color = INPUT_FILL

    # --- Calc: 節目 ---
    calc.Range("A1:D1").Value = [["Node date", "Ln DF", "Source / status", "Fwd (cont.)"]]
    calc.Range("A2").Formula2 = "=IF(SpotDate=\"\",\"\",SpotDate)"
    calc.Range("B2").Formula2 = "=IF(A2=\"\",\"\",0)"
    calc.Range("C2").Value = "Spot"
    for i in range(MEET_ROWS):
        r = MEET_FIRST + i
        s, e, pe = CALC_MEET_FIRST + 2 * i, CALC_MEET_FIRST + 2 * i + 1, CALC_MEET_FIRST + 2 * i - 1
        # 会合期間の起算日(前の満期より後ろなら節目を置き、隙間は直前の期間のフォワードを延ばす)
        calc.Range(f"A{s}").Formula2 = f"=IF(AND(Curve!H{r},Curve!E{r}>A{pe}),Curve!E{r},\"\")"
        calc.Range(f"B{s}").Formula2 = f"=IF(A{s}=\"\",\"\",B{pe}-D{pe}*(A{s}-A{pe})/365)"
        calc.Range(f"C{s}").Formula2 = f"=IF(A{s}=\"\",\"\",Curve!B{r}&\" start\")"
        calc.Range(f"A{e}").Formula2 = f"=IF(Curve!H{r},Curve!F{r},\"\")"
        calc.Range(f"D{e}").Formula2 = f"=IF(A{e}=\"\",\"\",LET(t,Curve!G{r}/365,LN(1+Curve!D{r}/100*t)/t))"
        calc.Range(f"B{e}").Formula2 = f"=IF(A{e}=\"\",\"\",IF(A{s}=\"\",B{pe},B{s})-D{e}*Curve!G{r}/365)"
        calc.Range(f"C{e}").Formula2 = f"=IF(A{e}=\"\",\"\",Curve!B{r})"
    calc.Range("H1:L1").Value = [["Quote row", "Start (M)", "Length (M)", "Rate (%)", "End date"]]
    calc.Range("H2").Formula2 = (
        f"=LET(sm,Curve!$C${QUOTE_FIRST}:$C${quote_last},lm,Curve!$D${QUOTE_FIRST}:$D${quote_last},"
        f"rt,Curve!$E${QUOTE_FIRST}:$E${quote_last},e,Curve!$G${QUOTE_FIRST}:$G${quote_last},"
        f"keep,(sm<>\"\")*(lm<>\"\")*(rt<>\"\")*(e<>\"\"),"
        f"IFERROR(SORTBY(FILTER(HSTACK(SEQUENCE({QUOTE_ROWS}),sm,lm,rt,e),keep),FILTER(e,keep),1),\"\"))")
    for row in range(CALC_QUOTE_FIRST, CALC_LAST + 1):
        calc.Range(f"A{row}").Formula2 = _quote_node_formula(row)
    calc.Range("F1:G1").Value = [["Node date", "Ln DF"]]
    calc.Range("F2").Formula2 = f"=FILTER(A2:B{CALC_LAST},A2:A{CALC_LAST}<>\"\")"
    for name in ("NodeDates", "NodeLn", "LNDF", "PAR"):
        wb.Names.Add(Name=name, RefersTo=NAMES[name])
    # 階段のグラフ用(O/N相当のフォワード: 1日単利)
    calc.Range("N1:O1").Value = [["Chart date", "O/N fwd (%)"]]
    calc.Range("N2").Formula2 = (
        "=IFERROR(LET(ds,NodeDates,ls,NodeLn,da,DROP(ds,-1),db,DROP(ds,1),"
        "f,-(DROP(ls,1)-DROP(ls,-1))/((db-da)/365),on,(EXP(f/365)-1)*365*100,"
        "HSTACK(TOCOL(HSTACK(da,db)),TOCOL(HSTACK(on,on)))),\"\")")
    calc.Range("A:A,F:F,L:L,N:N").NumberFormat = "yyyy-mm-dd"
    calc.Range("B:B,G:G").NumberFormat = "0.000000000000"
    calc.Range("D:D").NumberFormat = "0.000000000"
    calc.Range("O:O").NumberFormat = "0.0000"
    calc.Range("A:O").ColumnWidth = 13
    calc.Range("C:C").ColumnWidth = 24

    # --- Curve: スポットのカーブ ---
    curve.Range(f"M{OUT_HEAD - 1}").Value = "Spot-starting OIS (annual payments, ACT/365F)"
    heads = ["Tenor", "Months", "Start", "End", "Par rate (%)", "Zero (%)", "DF (spot=1)"]
    curve.Range(f"M{OUT_HEAD}:S{OUT_HEAD}").Value = [heads]
    tenors = output_tenors()
    for i, (label, months) in enumerate(tenors):
        o = OUT_FIRST + i
        curve.Range(f"M{o}:N{o}").Value = [[label, months]]
        curve.Range(f"O{o}").Formula2 = "=IF(SpotDate=\"\",\"\",SpotDate)"
        curve.Range(f"P{o}").Formula2 = f"=IF(SpotDate=\"\",\"\",MFADJ(EDATE(SpotDate,N{o})))"
        curve.Range(f"Q{o}").Formula2 = f"=IF(P{o}=\"\",\"\",IFERROR(PAR(0,N{o}),\"\"))"
        curve.Range(f"R{o}").Formula2 = f"=IF(Q{o}=\"\",\"\",-LNDF(P{o})/((P{o}-O{o})/365)*100)"
        curve.Range(f"S{o}").Formula2 = f"=IF(Q{o}=\"\",\"\",EXP(LNDF(P{o})))"
    out_last = OUT_FIRST + len(tenors) - 1
    curve.Range(f"M{out_last + 1}").Value = "Zero: continuous, ACT/365F. Blank = beyond the last node."

    # 書式
    for rng in (f"B{MEET_HEAD}:J{MEET_HEAD}", f"B{QUOTE_HEAD}:J{QUOTE_HEAD}", f"M{OUT_HEAD}:S{OUT_HEAD}"):
        curve.Range(rng).Font.Bold = True
        curve.Range(rng).Interior.Color = HEAD_FILL
    curve.Range(f"{TRADE_CELL}:{SPOT_CELL}").NumberFormat = "yyyy-mm-dd"
    curve.Range(f"C{MEET_FIRST}:C{meet_last},E{MEET_FIRST}:F{meet_last}").NumberFormat = "yyyy-mm-dd"
    curve.Range(f"F{QUOTE_FIRST}:G{quote_last},O{OUT_FIRST}:P{out_last}").NumberFormat = "yyyy-mm-dd"
    curve.Range(f"D{MEET_FIRST}:D{meet_last},I{MEET_FIRST}:I{meet_last}").NumberFormat = "0.00000"
    curve.Range(f"E{QUOTE_FIRST}:E{quote_last},I{QUOTE_FIRST}:I{quote_last}").NumberFormat = "0.00000"
    curve.Range(f"J{MEET_FIRST}:J{meet_last},J{QUOTE_FIRST}:J{quote_last}").NumberFormat = "0.00"
    curve.Range(f"Q{OUT_FIRST}:R{out_last}").NumberFormat = "0.00000"
    curve.Range(f"S{OUT_FIRST}:S{out_last}").NumberFormat = "0.0000000000"
    curve.Range("A:A").ColumnWidth = 2
    curve.Range("B:J").ColumnWidth = 13
    curve.Range("H:H").ColumnWidth = 22
    curve.Range("K:L").ColumnWidth = 3
    curve.Range("M:S").ColumnWidth = 13
    curve.Range("S:S").ColumnWidth = 15

    # 階段のグラフ(O/N相当のフォワード)
    top = curve.Range(f"M{out_last + 3}").Top
    left = curve.Range("M1").Left
    chart_obj = curve.ChartObjects().Add(left, top, 640, 300)
    chart = chart_obj.Chart
    chart.ChartType = 75  # xlXYScatterLinesNoMarkers
    series = chart.SeriesCollection().NewSeries()
    series.Name = "O/N forward (%)"
    series.XValues = calc.Range(f"N2:N{1 + CHART_ROWS}")
    series.Values = calc.Range(f"O2:O{1 + CHART_ROWS}")
    chart.HasTitle = True
    chart.ChartTitle.Text = "Overnight forward (step)"
    chart.HasLegend = False
    chart.Axes(1).TickLabels.NumberFormat = "yyyy-mm"
    chart.Axes(2).TickLabels.NumberFormat = "0.00"

    curve.Activate()
    curve.Range(TRADE_CELL).Select()
    xl.Calculation = -4105  # 自動
    xl.CalculateFull()
    path.unlink(missing_ok=True)
    wb.SaveAs(str(path), FileFormat=51)
    wb.Close(SaveChanges=False)
    print(f"作成: {path}")


# --- verify ---

def _scenarios() -> List[Dict]:
    from engine.boj.spot_curve import Quote
    rates = [1.2275, 1.265, 1.465, 1.5575, 1.68625, 1.76375, 1.85625, 1.94, 2.0125, 2.0875]
    fwd = [Quote("1y1y", 12, 12, 2.15), Quote("2y1y", 24, 12, 2.30), Quote("3y1y", 36, 12, 2.42)]
    return [
        dict(name="base", trade=date(2026, 10, 2), rates=rates, quotes=fwd),
        dict(name="meetings short of 1Y", trade=date(2026, 10, 2), rates=rates[:6], quotes=fwd),
        dict(name="optional 1y6m + 18M", trade=date(2026, 10, 2), rates=rates,
             quotes=fwd + [Quote("1y6m", 12, 6, 2.10), Quote("18M", 0, 18, 1.80)]),
        dict(name="18M only", trade=date(2026, 10, 2), rates=rates, quotes=fwd + [Quote("18M", 0, 18, 1.80)]),
        dict(name="not solvable / inside", trade=date(2026, 10, 2), rates=rates[:6],
             quotes=[Quote("18M", 0, 18, 1.8), Quote("6M", 0, 6, 1.5)] + fwd),
        dict(name="today (holiday-heavy year end)", trade=date(2026, 12, 15), rates=rates[:8], quotes=fwd),
        dict(name="weekend trade date", trade=date(2027, 2, 13), rates=rates[:7], quotes=fwd),
        dict(name="no meetings", trade=date(2028, 3, 1), rates=[], quotes=fwd + [Quote("1Y", 0, 12, 2.0)]),
    ]


def _fill(xl_book, trade: date, rates: List[float], quotes) -> None:
    curve = xl_book.Worksheets("Curve")
    curve.Range(TRADE_CELL).Value = _serial(trade)
    meet = [[r] for r in rates] + [[None]] * (MEET_ROWS - len(rates))
    curve.Range(f"D{MEET_FIRST}:D{MEET_FIRST + MEET_ROWS - 1}").Value = meet
    rows = [[q.label, q.start_months, q.length_months, q.rate] for q in quotes]
    rows += [[None, None, None, None]] * (QUOTE_ROWS - len(rows))
    curve.Range(f"B{QUOTE_FIRST}:E{QUOTE_FIRST + QUOTE_ROWS - 1}").Value = rows


def verify(path: Path) -> int:
    return _with_excel(_verify_in, path)


def _verify_in(xl, path: Path) -> int:
    from engine.boj.spot_curve import build_spot_curve, output_tenors, par_rate, quote_dates
    from engine.common.curve import spot_date_for

    worst = 0.0
    failures = 0
    wb = xl.Workbooks.Open(str(path), UpdateLinks=0, ReadOnly=True)
    curve = wb.Worksheets("Curve")
    tenors = output_tenors()
    out_last = OUT_FIRST + len(tenors) - 1
    for sc in _scenarios():
        _fill(wb, sc["trade"], sc["rates"], sc["quotes"])
        xl.CalculateFull()
        spot = spot_date_for(sc["trade"])
        decisions = [d for d in SCHEDULE if d > spot]
        py = build_spot_curve(sc["trade"], decisions, sc["rates"] + [None] * (len(decisions) - len(sc["rates"])),
                              sc["quotes"])
        problems = []
        if _date(curve.Range(SPOT_CELL).Value2) != py.spot_date:
            problems.append(f"spot {curve.Range(SPOT_CELL).Value2} != {py.spot_date}")
        meet = curve.Range(f"C{MEET_FIRST}:J{MEET_FIRST + MEET_ROWS - 1}").Value2
        used = [row for row in meet if row[5] is True]
        if len(used) != len(py.meetings):
            problems.append(f"meetings used {len(used)} != {len(py.meetings)}")
        for row, m in zip(used, py.meetings):
            if (_date(row[2]), _date(row[3])) != (m.start, m.end):
                problems.append(f"{m.label} dates {_date(row[2])}-{_date(row[3])} != {m.start}-{m.end}")
            worst = max(worst, abs(row[6] - m.rate))
        qrows = curve.Range(f"B{QUOTE_FIRST}:J{QUOTE_FIRST + len(sc['quotes']) - 1}").Value2
        for row, qres in zip(qrows, py.quotes):
            q = qres.quote
            ds = quote_dates(py.spot_date, q.start_months, q.length_months)
            if (_date(row[4]), _date(row[5])) != (ds[0], ds[-1]):
                problems.append(f"{q.label} dates {_date(row[4])}-{_date(row[5])} != {ds[0]}-{ds[-1]}")
            if row[6] != qres.status:
                problems.append(f"{q.label} status {row[6]!r} != {qres.status!r}")
            try:
                expected = par_rate(py, q.start_months, q.length_months)
            except ValueError:
                expected = ""
            if expected == "" or row[7] == "":
                if expected != row[7]:
                    problems.append(f"{q.label} curve rate {row[7]!r} != {expected!r}")
            else:
                worst = max(worst, abs(row[7] - expected))
        out = curve.Range(f"M{OUT_FIRST}:S{out_last}").Value2
        for row, (label, months) in zip(out, tenors):
            end = quote_dates(py.spot_date, 0, months)[-1]
            if _date(row[3]) != end:
                problems.append(f"{label} end {_date(row[3])} != {end}")
            try:
                expected = par_rate(py, 0, months)
                df = math.exp(py.log_df(end))
            except ValueError:
                expected, df = "", ""
            if expected == "" or row[4] == "":
                if expected != row[4]:
                    problems.append(f"{label} par {row[4]!r} != {expected!r}")
                continue
            worst = max(worst, abs(row[4] - expected), abs(row[6] - df) * 100)
        # 節目そのもの
        nodes = wb.Worksheets("Calc").Range("F2").SpillingToRange.Value2
        if [_date(n[0]) for n in nodes] != list(py.node_dates):
            problems.append("node dates differ")
        else:
            worst = max([worst] + [abs(n[1] - l) for n, l in zip(nodes, py.node_log_dfs)])
        print(f"{'OK' if not problems else 'NG'} {sc['name']} (trade {sc['trade']}, spot {py.spot_date}, "
              f"meetings {len(py.meetings)}, nodes {len(py.node_dates)})")
        for p in problems:
            print("   ", p)
        failures += bool(problems)

    # 日付だけを評価日をずらして確かめる(スポット日・出力の満期・フォワードの起算日と満期)
    bad_dates = 0
    d = date(2026, 1, 1)
    while d <= date(2029, 12, 31):
        curve.Range(TRADE_CELL).Value = _serial(d)
        xl.Calculate()
        spot = spot_date_for(d)
        got_spot = _date(curve.Range(SPOT_CELL).Value2)
        ends = [_date(r[0]) for r in curve.Range(f"P{OUT_FIRST}:P{out_last}").Value2]
        fq = curve.Range(f"F{QUOTE_FIRST}:G{QUOTE_FIRST + 2}").Value2
        exp_ends = [quote_dates(spot, 0, m)[-1] for _, m in tenors]
        exp_fq = [(quote_dates(spot, 12 * k, 12)[0], quote_dates(spot, 12 * k, 12)[-1]) for k in (1, 2, 3)]
        if got_spot != spot or ends != exp_ends or [(_date(a), _date(b)) for a, b in fq] != exp_fq:
            bad_dates += 1
            if bad_dates <= 5:
                print(f"NG dates trade {d}: spot {got_spot} vs {spot}")
        d += timedelta(days=3)
    print(f"{'OK' if not bad_dates else 'NG'} dates 2026-2029 every 3 days (mismatches {bad_dates})")
    failures += bool(bad_dates)
    print(f"max |Excel - Python| = {worst:.3e} (% for rates, ln DF for nodes, 1e-2 x DF)")
    wb.Close(SaveChanges=False)
    return 1 if failures or worst > 1e-9 else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("build", "verify"))
    parser.add_argument("--path", default=str(ROOT / BOOK))
    args = parser.parse_args(argv)
    path = Path(args.path).resolve()
    if args.command == "build":
        build(path)
        return 0
    return verify(path)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
