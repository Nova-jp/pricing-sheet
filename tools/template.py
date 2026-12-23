"""
作業用のブック(リポジトリ直下。gitignore済み)から、LSEGのデータを含まない雛形(templates/)を作る・検査する。

    python -m tools.template          # 直下のブック → templates/ に雛形と、その構造のテキスト(.txt)を書き出す
    python -m tools.template --check  # templates/ の雛形を検査する(pre-commitフック・GitHub Actionsが実行)
    python -m tools.template --diff   # templates/ の雛形と origin/main の雛形の違い(セル・数式・定義名)を出す
    python -m tools.template --compare [ブック ...]  # 作業用のブックが origin/main の雛形から遅れていないか

雛形の横に置く構造のテキスト(templates/<ブック>.txt、tools/book_text.py)は、PRの差分で数式の変化を
行単位で読むためのもの。検査で雛形と一致することを確かめる(手で直さない)。

場所ごとに消すのではなく、規則で一律に消す(LSEGのデータはほぼ全て数式の計算結果として入るため):
- 数式のセルの計算結果(キャッシュ値)を消す。数式と、手入力の値(コンベンション・フラグ等)は残す
- スピル範囲(t="array" の ref)のうち先頭以外のセルの値を消す(スピル結果は値のセルとして保存される)
- RECEIVE_AREAS に宣言した受信領域(LSEGアドインが値として書き込む範囲・会社のデータの貼り付け先)を消す
- グラフのキャッシュ、外部リンクのキャッシュ、RTDのキャッシュ(volatileDependencies)を消す
- ローカルの絶対パスと、作成者・更新者の名前を消す。開いたときに全再計算する設定にする

検査は「雛形にもう一度同じ処理をかけても変わらないこと」で行う(作る処理と検査の判断が食い違わない)。
これに、知らない部品が無いこと、ローカルのパスが無いこと、配列UDFのセルが動的配列(cm属性)のままで
あることを加える。標準ライブラリだけで動く(QuantLib・Excelは不要)。
"""

import argparse
import ast
import difflib
import io
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from tools.book_text import book_text

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = ROOT / "templates"
TEXT_SUFFIX = ".txt"  # 雛形の構造のテキスト: templates/<ブック>.txt
DEFAULT_BASE = "origin/main"

# 雛形にするブック → {シート名: その行以降を消す行番号、または値を消す範囲("B4:B34"。カンマ区切りで複数可)}
# (LSEGアドインが値として書き込む受信領域・会社のデータを貼る・入れる場所)
Area = Union[int, str]
RECEIVE_AREAS: Dict[str, Dict[str, Area]] = {
    # Control!B3 は評価日(取引日)の入力。日付を入れたまま雛形を作るとその日付が残るので消す(全ブック共通の
    # Controlシート。docs/decisions.md の「評価日」)
    "PricingSheet.xlsm": {"Control": "B3"},
    "SwapAnalysis.xlsm": {"Control": "B3"},
    "BondOption.xlsm": {"Control": "B3"},
    # 会社のリスク・約定・保有銘柄のシートをそのまま貼る生シート(全行)、取引日(Control!B3)、
    # 日中の取引の入力(PositionシートのM80:T129 = 現物・スワップ、M134:P143 = 先物、M149:T168 = 先物オプション、
    # M174:V193 = 現物オプション、M199:U218 = スワップション)と、満期が近いオプションのITM/OTMの選択(BS35:BS74。オプションの名前が入る)、
    # PcaRiskの手で足すデルタ(J58:J81・S58:S81)。値は消し、数式だけ残す。Setupの列名・
    # dataset名・テナーの対応(黄色のセル)は社内データではないので残す(毎回入れ直さずに済むように。ユーザー指示 2026-11-03)
    "PositionSheet.xlsm": {
        "Raw_IR": 1, "Raw_IRVOL": 1, "Raw_Swaption": 1, "Raw_BondOption": 1, "Raw_JGB": 1, "Control": "B3",
        "Position": "M80:T129,M134:P143,M149:T168,M174:V193,M199:U218,BS35:BS74",
        "PcaRisk": "J58:J81,S58:S81",  # 手で足すデルタ(ポジションの値)
        "Report": "J4:J27,Y4:Z27",  # 今日の新しい取引のデルタ・ガンマの手入力
    },
    "LiveScreen.xlsm": {},
    "FutOption.xlsm": {"Control": "B3"},
    "historical_data.xlsx": {"Raw": 3, "RawFixing": 3, "RawVol": 3},
    # 配布用の単独ブック(tools/boj_spot_curve_book.py が作る)。取引日・会合スワップのレート・フォワード等の
    # レート(LSEG等の値を入れる場所)を消す。会合の決定日(日銀公表)・休日・任意の行の起算と長さは残す
    "BojSpotCurve.xlsx": {"Curve": "C5,D10:D29,E33:E42"},
}

# 生シートの作り物の見本(templates/raw_samples/、tools/raw_sample.py)。CSVとREADME.mdだけを置く
RAW_SAMPLE_DIR = "raw_samples"


def raw_sample_odd_files(directory: Path) -> List[str]:
    """見本のフォルダにある、CSVとREADME.md以外のファイル(ブック等が紛れ込んでいないか)。"""
    if not directory.exists():
        return []
    return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*")
                  if p.is_file() and not (p.suffix.lower() == ".csv" or p.name == "README.md"))


# 雛形に入ってよい部品(これ以外があれば検査で失敗させ、消す対象か許可する対象かを人が判断する)
ALLOWED_PARTS = [re.compile(p) for p in (
    r"\[Content_Types\]\.xml",
    r"_rels/\.rels",
    r"docProps/(core|app)\.xml",
    r"xl/workbook\.xml",
    r"xl/_rels/workbook\.xml\.rels",
    r"xl/worksheets/sheet\d+\.xml",
    r"xl/worksheets/_rels/sheet\d+\.xml\.rels",
    r"xl/theme/theme\d+\.xml",
    r"xl/styles\.xml",
    r"xl/sharedStrings\.xml",
    r"xl/metadata\.xml",
    # 動的配列のセルのエラー値(#NAME?等)の種類だけを持つ部品(errorType等の整数。データは入らない)
    r"xl/richData/(rdRichValueTypes|rdrichvaluestructure|rdrichvalue)\.xml",
    r"xl/calcChain\.xml",
    r"xl/vbaProject\.bin",
    r"xl/customProperty\d+\.bin",  # LSEGアドインの関数の呼び出し条件(RIC一覧・期間・出力範囲)
    r"xl/printerSettings/printerSettings\d+\.bin",
    r"xl/webextensions/(taskpanes|webextension\d+)\.xml",
    r"xl/webextensions/_rels/taskpanes\.xml\.rels",
    r"xl/drawings/drawing\d+\.xml",
    r"xl/drawings/_rels/drawing\d+\.xml\.rels",
    r"xl/charts/(chart|style|colors)\d+\.xml",
    r"xl/charts/_rels/chart\d+\.xml\.rels",
    r"xl/externalLinks/externalLink\d+\.xml",
    r"xl/externalLinks/_rels/externalLink\d+\.xml\.rels",
)]

# 丸ごと削除する部品(Excelが開いたときに作り直す)
REMOVED_PARTS = {"xl/volatileDependencies.xml"}  # RTD(RtGet等)の受信値のキャッシュ

# ローカルのパスの検査から除く部品。vbaProject.binにはxlwingsアドインへの参照(絶対パス)が
# バイナリで入っていて消せない(既知・CLAUDE.md参照)
PATH_CHECK_EXEMPT = {"xl/vbaProject.bin"}
LOCAL_PATH_PATTERNS = (re.compile(rb"[a-z]:\\users\\", re.I), re.compile(rb"file:///", re.I))

UDF_MODULES = (
    ROOT / "engine" / "swap_pricing" / "udf.py",
    ROOT / "engine" / "swap_pricing" / "pricing" / "udf.py",
    ROOT / "engine" / "swap_pricing" / "historical" / "udf.py",
    ROOT / "engine" / "boj" / "udf.py",
    ROOT / "engine" / "swap_pricing" / "asw" / "udf.py",
    ROOT / "engine" / "pca" / "udf.py",
    ROOT / "engine" / "vol" / "udf.py",
    ROOT / "engine" / "bond_option" / "udf.py",
    ROOT / "engine" / "position" / "udf.py",
    ROOT / "engine" / "live_screen" / "udf.py",
    ROOT / "engine" / "fut_option" / "udf.py",
    ROOT / "engine" / "common" / "calendar_udf.py",
    ROOT / "engine" / "common" / "live_udf.py",
    ROOT / "engine" / "common" / "pca_udf.py",
    ROOT / "engine" / "common" / "status_udf.py",
)

_CELL = re.compile(r'<c r="([A-Z]+)(\d+)"([^>]*?)(?:/>|>(.*?)</c>)', re.S)
_REF = re.compile(r"([A-Z]+)(\d+)")

Parts = List[Tuple[str, bytes]]


def _col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - ord("A") + 1
    return n


def _range_bounds(ref: str) -> Tuple[int, int, int, int]:
    """"A28:D494" → (行の始め, 行の終わり, 列の始め, 列の終わり)。"""
    first, _, last = ref.partition(":")
    c1, r1 = _REF.fullmatch(first).groups()
    c2, r2 = _REF.fullmatch(last or first).groups()
    return int(r1), int(r2), _col_number(c1), _col_number(c2)


def _spill_cells(xml: str) -> Set[Tuple[int, int]]:
    """配列数式(t="array")の ref 範囲に入るセル(行, 列)。先頭セル(数式のあるセル)は数式として扱われる。"""
    cells = set()
    for m in _CELL.finditer(xml):
        f = re.match(r"<f([^>]*)", m.group(4) or "")
        if f and 't="array"' in f.group(1):
            ref = re.search(r'ref="([^"]+)"', f.group(1))
            if ref:
                r1, r2, c1, c2 = _range_bounds(ref.group(1))
                cells.update((r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1))
    return cells


def _in_area(area: Optional[Area], row: int, col: int) -> bool:
    """受信領域(行番号=その行以降、範囲の文字列=その範囲。カンマ区切りで複数)に入るか。"""
    if area is None:
        return False
    if isinstance(area, int):
        return row >= area
    for part in area.split(","):
        r1, r2, c1, c2 = _range_bounds(part.strip())
        if r1 <= row <= r2 and c1 <= col <= c2:
            return True
    return False


def clean_sheet(xml: str, area: Optional[Area] = None) -> str:
    """シートのセルから計算結果・スピル結果・受信領域の値を消す(数式と手入力の値は残す)。"""
    spill = _spill_cells(xml)

    def in_spill(row: int, col: int) -> bool:
        return (row, col) in spill

    def repl(m: re.Match) -> str:
        letters, row_text, attrs, body = m.group(1), m.group(2), m.group(3), m.group(4) or ""
        row, col = int(row_text), _col_number(letters)
        f = re.search(r"<f[^>]*/>|<f[^>]*>.*?</f>", body, re.S)
        if f:
            # 計算結果(v)と値の型(t)・値のメタデータ(vm)を消し、数式だけ残す
            attrs = re.sub(r'\s(t|vm)="[^"]*"', "", attrs)
            return f'<c r="{letters}{row_text}"{attrs}>{f.group(0)}</c>'
        if _in_area(area, row, col) or in_spill(row, col):
            style = re.search(r'\ss="[^"]*"', attrs)
            return f'<c r="{letters}{row_text}"{style.group(0)}/>' if style else ""
        return m.group(0)

    return _CELL.sub(repl, xml)


def _used_string_indices(sheets: List[str]) -> Set[int]:
    used = set()
    for xml in sheets:
        for m in _CELL.finditer(xml):
            if 't="s"' in m.group(3):
                v = re.search(r"<v>(\d+)</v>", m.group(4) or "")
                if v:
                    used.add(int(v.group(1)))
    return used


def clean_shared_strings(xml: str, used: Set[int]) -> str:
    """どのセルからも参照されない文字列を空にする(番号がずれないよう要素は残す)。"""
    index = iter(range(10 ** 9))

    def repl(m: re.Match) -> str:
        return m.group(0) if next(index) in used else "<si><t></t></si>"

    return re.sub(r"<si>.*?</si>|<si/>", repl, xml, flags=re.S)


def clean_chart(xml: str) -> str:
    return re.sub(r"<c:(numCache|strCache)>.*?</c:\1>", "", xml, flags=re.S)


def clean_external_link(xml: str) -> str:
    # 空の <sheetData sheetId="0"/> を巻き込まないよう、開始タグは「/>」で終わらないものだけ
    xml = re.sub(r'(<sheetData sheetId="\d+")[^>/]*>.*?</sheetData>', r"\1/>", xml, flags=re.S)
    return re.sub(r"<xxl21:alternateUrls>.*?</xxl21:alternateUrls>", "", xml, flags=re.S)


def clean_workbook(xml: str) -> str:
    xml = re.sub(r"<mc:AlternateContent[^>]*><mc:Choice[^>]*><x15ac:absPath[^>]*/></mc:Choice></mc:AlternateContent>",
                 "", xml)
    if "fullCalcOnLoad" not in xml:
        xml = re.sub(r"<calcPr\b", '<calcPr fullCalcOnLoad="1"', xml, count=1)
    return xml


def clean_core_properties(xml: str) -> str:
    return re.sub(r"<(dc:creator|cp:lastModifiedBy)>[^<]*</\1>", r"<\1></\1>", xml)


def _remove_part_references(name: str, xml: str) -> str:
    """[Content_Types].xml と rels から、削除する部品・ローカルの絶対パスへの参照を消す。"""
    for part in REMOVED_PARTS:
        if name == "[Content_Types].xml":
            xml = re.sub(r'<Override PartName="/%s"[^>]*/>' % re.escape(part), "", xml)
        elif name == "xl/_rels/workbook.xml.rels":
            target = part.removeprefix("xl/")
            xml = re.sub(r'<Relationship [^>]*Target="/?(xl/)?%s"[^>]*/>' % re.escape(target), "", xml)
    if name.startswith("xl/externalLinks/_rels/"):
        xml = re.sub(r'<Relationship [^>]*Target="file:///[^"]*"[^>]*/>', "", xml)
    return xml


def _sheet_paths(parts: Dict[str, bytes]) -> Dict[str, str]:
    """シート名 → 部品名(xl/worksheets/sheetN.xml)。"""
    workbook = parts["xl/workbook.xml"].decode("utf-8")
    rels = parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
    targets = {}
    for rel in re.findall(r"<Relationship [^>]*>", rels):
        rid = re.search(r'Id="([^"]+)"', rel).group(1)
        targets[rid] = "xl/" + re.search(r'Target="([^"]+)"', rel).group(1).lstrip("/").removeprefix("xl/")
    return {name: targets[rid] for name, rid in re.findall(r'<sheet name="([^"]+)"[^>]*r:id="([^"]+)"', workbook)}


def make_template(parts: Parts, receive_areas: Dict[str, Area]) -> Parts:
    """ブックの部品の並び → 雛形の部品の並び(順序は保つ)。"""
    contents = dict(parts)
    sheet_paths = _sheet_paths(contents)
    unknown = set(receive_areas) - set(sheet_paths)
    if unknown:
        raise ValueError(f"受信領域に宣言したシートがありません: {sorted(unknown)}")
    clear_areas = {sheet_paths[s]: area for s, area in receive_areas.items()}

    cleaned: Dict[str, str] = {}
    for name, data in parts:
        if not name.endswith((".xml", ".rels")) or name in REMOVED_PARTS:
            continue
        xml = data.decode("utf-8")
        if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
            xml = clean_sheet(xml, clear_areas.get(name))
        elif re.fullmatch(r"xl/charts/chart\d+\.xml", name):
            xml = clean_chart(xml)
        elif re.fullmatch(r"xl/externalLinks/externalLink\d+\.xml", name):
            xml = clean_external_link(xml)
        elif name == "xl/workbook.xml":
            xml = clean_workbook(xml)
        elif name == "docProps/core.xml":
            xml = clean_core_properties(xml)
        cleaned[name] = _remove_part_references(name, xml)

    if "xl/sharedStrings.xml" in cleaned:
        sheets = [v for k, v in cleaned.items() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", k)]
        cleaned["xl/sharedStrings.xml"] = clean_shared_strings(
            cleaned["xl/sharedStrings.xml"], _used_string_indices(sheets))

    return [(name, cleaned[name].encode("utf-8") if name in cleaned else data)
            for name, data in parts if name not in REMOVED_PARTS]


def array_udf_names(modules=UDF_MODULES) -> Set[str]:
    """配列を返すUDF(戻り値の型が List[...] の @xw.func)の名前。udf.py から読むので一覧の手入力は不要。"""
    names = set()
    for path in modules:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if (isinstance(node, ast.FunctionDef) and node.returns is not None
                    and ast.unparse(node.returns).startswith("List[")
                    and any("func" in ast.unparse(d) for d in node.decorator_list)):
                names.add(node.name)
    return names


def check_template(parts: Parts, receive_areas: Dict[str, Area], array_udfs: Set[str]) -> List[str]:
    """雛形の問題点の一覧(空なら合格)。"""
    problems = []
    contents = dict(parts)
    for name in contents:
        if name in REMOVED_PARTS:
            problems.append(f"削除すべき部品が残っています(python -m tools.template で作り直す): {name}")
        elif not any(p.fullmatch(name) for p in ALLOWED_PARTS):
            problems.append(f"知らない部品があります(データが入る場所か確認し、tools/template.pyに追加): {name}")
        if name not in PATH_CHECK_EXEMPT and any(p.search(contents[name]) for p in LOCAL_PATH_PATTERNS):
            problems.append(f"ローカルのパスが入っています: {name}")
    try:
        remade = dict(make_template(parts, receive_areas))
    except (ValueError, KeyError, AttributeError) as exc:
        return problems + [f"雛形の処理に失敗しました: {exc}"]
    for name, data in parts:
        if name in remade and remade[name] != data:
            problems.append(f"データが残っています(python -m tools.template で作り直す): {name}")
    for name, xml in ((n, d.decode("utf-8")) for n, d in parts if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)):
        for m in _CELL.finditer(xml):
            f = re.search(r"<f[^>]*>([^<]*)</f>", m.group(4) or "")
            # INDEX(配列UDF(…), 行, 列)で1つだけ取り出すセルは、Excel自身が旧式の数式として保存する
            # (.Formulaにも@が付かず、旧式と動的配列で結果が同じ)ので除く
            if f and 'cm="' not in m.group(3) and any(
                    re.search(r"(?<!INDEX\()\b%s\(" % u, f.group(1)) for u in array_udfs):
                problems.append(f"配列UDFのセルが動的配列ではありません(.Formula2で入れ直す): {name} {m.group(1)}{m.group(2)}")
    return problems


def _read(source) -> Parts:
    """ファイルのパス、またはブックのバイト列 → 部品の並び。"""
    with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as z:
        return [(info.filename, z.read(info)) for info in z.infolist()]


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True)


def _workbooks_outside_templates() -> List[str]:
    """templates/ 以外にあるgit管理下のブック。git ls-files はインデックス(次にコミットされる中身)を
    列挙するので、HEADとの差分の有無に関係なく見つかる(差分で探すと、HEADと同じ内容を
    add -f したブックを見逃す)。"""
    names = _git("ls-files", "-z").stdout.decode("utf-8", "replace").split("\0")
    return [n for n in names if n.lower().endswith((".xlsx", ".xlsm", ".xls")) and not n.startswith("templates/")]


def notebook_has_outputs(text: str) -> bool:
    """ノートブック(.ipynb のJSON)のコードセルに出力か実行番号が残っているか。出力にはDBの値(LSEG等)が入る。"""
    import json
    cells = json.loads(text).get("cells", [])
    return any(c.get("outputs") or c.get("execution_count") is not None for c in cells if c.get("cell_type") == "code")


def _notebooks_with_outputs() -> List[str]:
    """git管理下(インデックス=次にコミットされる中身)のノートブックのうち、出力が残っているもの。"""
    names = _git("ls-files", "-z").stdout.decode("utf-8", "replace").split("\0")
    out = []
    for n in names:
        if n.lower().endswith(".ipynb"):
            shown = _git("show", f":{n}")
            if shown.returncode == 0 and notebook_has_outputs(shown.stdout.decode("utf-8")):
                out.append(n)
    return out


def _write(path: Path, parts: Parts, source: Path) -> None:
    with zipfile.ZipFile(source) as zin:
        infos = {info.filename: info for info in zin.infolist()}
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(tmp, "w") as zout:
        for name, data in parts:
            zout.writestr(infos[name], data, compress_type=zipfile.ZIP_DEFLATED)
    tmp.replace(path)


def make_all() -> int:
    TEMPLATE_DIR.mkdir(exist_ok=True)
    status = 0
    for book, areas in RECEIVE_AREAS.items():
        source = ROOT / book
        if not source.exists():
            print(f"スキップ(作業用のブックがありません): {book}")
            continue
        if (ROOT / f"~${book}").exists():
            print(f"エラー: {book} がExcelで開かれています。保存して閉じてから実行してください")
            status = 1
            continue
        parts = make_template(_read(source), areas)
        _write(TEMPLATE_DIR / book, parts, source)
        _text_path(book).write_bytes(book_text(parts).encode("utf-8"))
        print(f"作成: templates/{book}{{,{TEXT_SUFFIX}}}")
    status = status or check_all()
    _warn_if_behind(DEFAULT_BASE)
    print(f"意図した変更だけか確かめる: python -m tools.template --diff(または git diff {DEFAULT_BASE} -- templates/*{TEXT_SUFFIX})")
    return status


def _text_path(book: str) -> Path:
    return TEMPLATE_DIR / (book + TEXT_SUFFIX)


def _show(spec: str) -> Optional[bytes]:
    """git show の中身(無ければ None)。spec は ":path"(ステージ済み)か "ref:path"。"""
    shown = _git("show", spec)
    return shown.stdout if shown.returncode == 0 else None


def _fetch(base: str) -> None:
    """origin/… と比べるときは、比べる前に取ってくる(古い origin/main と比べても意味がない)。"""
    if base.startswith("origin/"):
        fetched = _git("fetch", "-q", "origin", base.split("/", 1)[1])
        if fetched.returncode:
            print(f"注意: git fetch に失敗しました。最後に取ってきた {base} と比べます")


def _warn_if_behind(base: str) -> bool:
    """HEAD に base の最新が入っていなければ警告する(True=入っていない)。"""
    result = _git("merge-base", "--is-ancestor", base, "HEAD")
    if result.returncode == 1:
        print(f"警告: このブランチに {base} の最新が入っていません(分岐したあとに main が進んでいる)。"
              f"git rebase {base} してから、ブックに main の変更が入っているかを確かめて雛形を作り直す")
        return True
    if result.returncode:
        print(f"注意: {base} が見つからないので、main との前後関係は確かめていません")
    return False


def _print_diff(old: str, new: str, old_name: str, new_name: str) -> bool:
    """構造のテキストの差分を出す(True=違いがある)。1行に場所(シート!セル)が入るので前後の文脈は出さない。"""
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), old_name, new_name, lineterm="", n=0))
    for line in lines:
        print(line)
    return bool(lines)


def _base_text(base: str, book: str) -> str:
    data = _show(f"{base}:templates/{book}")
    return book_text(_read(data)) if data is not None else ""


def diff_all(base: str = DEFAULT_BASE) -> int:
    """templates/ の雛形(作業中のファイル)と base の雛形の違いを、セル・数式・定義名の単位で出す。"""
    _fetch(base)
    _warn_if_behind(base)
    for book in RECEIVE_AREAS:
        path = TEMPLATE_DIR / book
        if not path.exists():
            continue
        if not _print_diff(_base_text(base, book), book_text(_read(path)), f"{base}:templates/{book}",
                           f"templates/{book}"):
            print(f"同じ: templates/{book}")
    return 0


def _main_checkout() -> Path:
    """直下(worktreeの元のフォルダ)。作業用のブックとDBはここにある。"""
    common = _git("rev-parse", "--path-format=absolute", "--git-common-dir").stdout.decode("utf-8").strip()
    return Path(common).parent if common else ROOT


def compare_all(paths: List[str], base: str = DEFAULT_BASE) -> int:
    """作業用のブックを雛形にした構造と、base の雛形を比べる(違いがあれば1)。

    直下のブックは git の外なので、マージした変更を直下に当て忘れると、main の雛形より古いまま残る。
    その古いブックから雛形を作ると、main の変更を黙って巻き戻す(PR #80 で起きた)。worktreeにブックを
    コピーする前と、雛形を作る前に流す。手で入れた値(評価日等)の違いも出るので、出た行は目で見て判断する。
    """
    _fetch(base)
    books = [Path(p) for p in paths] or [_main_checkout() / b for b in RECEIVE_AREAS if (_main_checkout() / b).exists()]
    status = 0
    for path in books:
        if path.name not in RECEIVE_AREAS:
            print(f"NG {path}: 雛形にするブックではありません(RECEIVE_AREASにありません)")
            status = 1
            continue
        try:
            text = book_text(make_template(_read(path), RECEIVE_AREAS[path.name]))
        except (OSError, zipfile.BadZipFile) as exc:
            print(f"NG {path}: 読めません({exc})")
            status = 1
            continue
        if _print_diff(_base_text(base, path.name), text, f"{base}:templates/{path.name}", str(path)):
            print(f"NG {path}: {base} の雛形と違います(上の - が main にあってブックに無いもの、+ がブックだけにあるもの)")
            status = 1
        else:
            print(f"OK {path}: {base} の雛形と同じ")
    if status:
        print("- の行が main でマージ済みの変更なら、ブックに当て忘れています。当ててから使う・コピーする")
    return status


def check_all(staged: bool = False) -> int:
    """templates/ の雛形を検査する。staged=True ならファイルではなくステージ済みの内容(コミットされる中身)を検査する。"""
    array_udfs = array_udf_names()
    status = 0
    for book, areas in RECEIVE_AREAS.items():
        if staged:
            shown = _git("show", f":templates/{book}")
            source = shown.stdout if shown.returncode == 0 else None
        else:
            source = TEMPLATE_DIR / book if (TEMPLATE_DIR / book).exists() else None
        if source is None:
            print(f"NG templates/{book}: ありません")
            status = 1
            continue
        parts = _read(source)
        problems = check_template(parts, areas, array_udfs)
        text = _show(f":templates/{book}{TEXT_SUFFIX}") if staged else (
            _text_path(book).read_bytes() if _text_path(book).exists() else None)
        if text is None:
            problems.append(f"構造のテキストがありません(python -m tools.template で作り直す): templates/{book}{TEXT_SUFFIX}")
        elif text.replace(b"\r\n", b"\n") != book_text(parts).encode("utf-8"):
            problems.append(f"構造のテキストが雛形と一致しません(手で直さず python -m tools.template で作り直す): "
                            f"templates/{book}{TEXT_SUFFIX}")
        print(f"{'NG' if problems else 'OK'} templates/{book}")
        for p in problems:
            print(f"  - {p}")
        status |= bool(problems)
    if not staged:
        known = set(RECEIVE_AREAS) | {b + TEXT_SUFFIX for b in RECEIVE_AREAS} | {RAW_SAMPLE_DIR}
        extra = sorted(p.name for p in TEMPLATE_DIR.glob("*") if p.name not in known)
        if extra:
            print(f"NG templates/ に未登録のファイルがあります(RECEIVE_AREASに追加する): {extra}")
            status = 1
        odd = raw_sample_odd_files(TEMPLATE_DIR / RAW_SAMPLE_DIR)
        if odd:
            print(f"NG templates/{RAW_SAMPLE_DIR}/ にはCSVとREADME.mdだけを置く(tools/raw_sample.py): {odd}")
            status = 1
    outside = _workbooks_outside_templates()
    if outside:
        print(f"NG 作業用のブックがgitに入っています(コミットしてよいのは templates/ だけ): {outside}")
        status = 1
    with_outputs = _notebooks_with_outputs()
    if with_outputs:
        print(f"NG ノートブックに出力が残っています(データが入る。出力を消してからコミットする): {with_outputs}")
        status = 1
    return status


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--check", action="store_true", help="templates/ の雛形を検査するだけ")
    parser.add_argument("--staged", action="store_true", help="--check でステージ済みの内容を検査する(pre-commitフック用)")
    parser.add_argument("--diff", action="store_true", help="templates/ の雛形と --base の雛形の違いを出す")
    parser.add_argument("--compare", nargs="*", metavar="BOOK",
                        help="作業用のブック(省略時は直下のブック全部)が --base の雛形と同じかを確かめる")
    parser.add_argument("--base", default=DEFAULT_BASE, help=f"--diff・--compare で比べる相手(既定 {DEFAULT_BASE})")
    args = parser.parse_args(argv)
    if args.check:
        return check_all(staged=args.staged)
    if args.diff:
        return diff_all(args.base)
    if args.compare is not None:
        return compare_all(args.compare, args.base)
    return make_all()


if __name__ == "__main__":
    sys.exit(main())
