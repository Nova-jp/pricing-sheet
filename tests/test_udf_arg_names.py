"""UDFの引数名がVBAの予約語と衝突しないことのテスト。

xlwingsのImport Functionsは、引数名をそのまま使ってVBAのラッパー(xlwings_udfs)を書く。予約語(End等)が
あるとモジュールがコンパイルできず、「MacroOptions メソッドが失敗しました 1004」になって全UDFが登録されない
(2026-09のswap_pricingの end、2026-10-19のJapanHolidaysの end で2回起きた)。

型注釈も同じくxlwingsが読む(変換の指定)。`-> object` のように変換の無い型だと、Excelへ書き出すところで
エラーの文字列がセルに入る(2026-12のPosExpiryCutoff。関数を直接呼ぶテストでは気づけない)。
"""

import ast
import importlib
import os
import sys
import unittest
from pathlib import Path

from xlwings.conversion import accessors

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools.template import UDF_MODULES  # noqa: E402

# VBAの予約語(引数名に使えないもの)。大文字小文字は区別しない
VBA_RESERVED = {
    "and", "as", "boolean", "byref", "byte", "byval", "call", "case", "const", "currency", "date", "declare",
    "dim", "do", "double", "each", "else", "elseif", "empty", "end", "enum", "eqv", "erase", "error", "event",
    "exit", "false", "for", "friend", "function", "get", "global", "gosub", "goto", "if", "imp", "implements",
    "in", "integer", "is", "let", "lib", "like", "long", "loop", "lset", "me", "mod", "new", "next", "not",
    "nothing", "null", "object", "on", "option", "optional", "or", "paramarray", "preserve", "private",
    "property", "public", "raiseevent", "redim", "rem", "resume", "return", "rset", "select", "set", "single",
    "static", "step", "stop", "string", "sub", "then", "to", "true", "type", "typeof", "until", "variant",
    "wend", "while", "with", "xor",
}


REPO_ROOT = Path(__file__).resolve().parent.parent


def _udf_converters():
    """engine/ の全UDF(@xw.func)の (モジュール, 関数, 引数名 or "return", 変換の指定)。"""
    for path in sorted((REPO_ROOT / "engine").rglob("*.py")):
        if "@xw.func" not in path.read_text(encoding="utf-8"):
            continue
        name = ".".join(path.relative_to(REPO_ROOT).with_suffix("").parts)
        for fname, f in vars(importlib.import_module(name)).items():
            info = getattr(f, "__xlfunc__", None)
            if info is None or getattr(f, "__module__", None) != name:
                continue
            for a in info["args"]:
                yield name, fname, a["name"], a["options"].get("convert")
            yield name, fname, "return", info["ret"]["options"].get("convert")


def _udf_params():
    for path in UDF_MODULES:
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef) and any("func" in ast.unparse(d) for d in node.decorator_list):
                for arg in node.args.args:
                    yield path.name, node.name, arg.arg


class UdfArgNamesTest(unittest.TestCase):
    def test_no_vba_reserved_words(self):
        bad = [(f, n, a) for f, n, a in _udf_params() if a.lower() in VBA_RESERVED]
        self.assertEqual(bad, [])

    def test_converters_exist(self):
        found = list(_udf_converters())
        self.assertIn(("engine.position.udf", "PosBusinessDays", "return", int), found)  # 全UDFを読めている
        bad = [x for x in found if x[3] is not None and not hasattr(accessors.get(x[3], x[3]), "router")]
        self.assertEqual(bad, [])

    def test_reads_udfs(self):
        self.assertIn(("calendar_udf.py", "JapanHolidays", "start_date"), set(_udf_params()))


if __name__ == "__main__":
    unittest.main()
