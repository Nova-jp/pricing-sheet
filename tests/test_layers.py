"""
層と依存の向き(docs/architecture.md の「層と依存の向き」)のテスト。

実行方法:
    python -m unittest tests.test_layers -v
    ソースの構文木で import を調べる(実行はしない)。決まりは3つ:
    1. 本体(engine/・tools/・直下のブックの .py)は research と Neon を使わない(下から上を使わない)
    2. engine/common はブックごとのパッケージを使わない。ブックごとのパッケージどうしも使い合わない(独立)
    3. research で外部(Neon・LSEG)に直接繋ぐのは research/quant/sources/ だけ
       (engine の部品を通して LSEG・SQLite を読むのはよい。research は engine のどこを使ってもよい)
"""

import ast
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE = REPO_ROOT / "engine"
RESEARCH = REPO_ROOT / "research"

# Neon(Postgres)に繋ぐドライバ。本体では使わない
NEON_MODULES = ("psycopg", "psycopg2", "psycopg_pool", "asyncpg", "sqlalchemy")
# Neonの接続先・接続文字列を表す文字列(コード中の文字列定数で探す。docstring・コメントの「Neon」は対象外)
NEON_STRINGS = ("neon.tech", "NEON_")
# 外部に直接繋ぐもの(research では sources/ だけ)
EXTERNAL_MODULES = (*NEON_MODULES, "lseg", "refinitiv", "eikon", "urllib.request", "requests", "httpx")


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _imports(path: Path):
    """絶対 import のモジュール名(相対 import はパッケージの中なので対象外)。"""
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def _strings(path: Path):
    """docstring を除いた文字列定数。"""
    tree = _tree(path)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.value


def _is(name: str, modules) -> bool:
    return any(name == m or name.startswith(m + ".") for m in modules)


def _py(root: Path):
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _book_packages():
    return sorted(p.name for p in ENGINE.iterdir() if p.is_dir() and (p / "__init__.py").exists() and p.name != "common")


class MainDoesNotUseResearchOrNeonTest(unittest.TestCase):
    """決まり1: 本体は会社PCで動く。research・Neonに頼らない。"""

    def files(self):
        files = [*_py(ENGINE), *_py(REPO_ROOT / "tools"), *sorted(REPO_ROOT.glob("*.py"))]
        self.assertTrue(files)
        return files

    def test_no_research(self):
        bad = [f"{_rel(p)}: {n}" for p in self.files() for n in _imports(p) if _is(n, ("research",))]
        self.assertEqual(bad, [], "engine/・tools/・ブックの.py から research を使わない")

    def test_no_neon(self):
        bad = [f"{_rel(p)}: {n}" for p in self.files() for n in _imports(p) if _is(n, NEON_MODULES)]
        bad += [
            f"{_rel(p)}: {s!r}" for p in self.files() for s in _strings(p) if any(k in s for k in NEON_STRINGS)
        ]
        self.assertEqual(bad, [], "本体から Neon に繋がない(Neon は research/quant/sources/ だけ)")


class EnginePackagesTest(unittest.TestCase):
    """決まり2: common は土台、ブックごとのパッケージは兄弟どうし独立。"""

    def test_books_found(self):
        self.assertIn("swap_pricing", _book_packages())
        self.assertIn("position", _book_packages())

    def test_common_does_not_use_books(self):
        books = tuple(f"engine.{b}" for b in _book_packages())
        bad = [f"{_rel(p)}: {n}" for p in _py(ENGINE / "common") for n in _imports(p) if _is(n, books)]
        self.assertEqual(bad, [], "engine/common からブックごとのパッケージを使わない")

    def test_books_are_independent(self):
        bad = []
        for book in _book_packages():
            others = tuple(f"engine.{b}" for b in _book_packages() if b != book)
            bad += [f"{_rel(p)}: {n}" for p in _py(ENGINE / book) for n in _imports(p) if _is(n, others)]
        self.assertEqual(bad, [], "ブックごとのパッケージどうしは使い合わない(要るものは engine/common へ)")


class ResearchExternalAccessTest(unittest.TestCase):
    """決まり3: research で外部に直接繋ぐのは quant/sources/ だけ。"""

    def test_only_sources_connect(self):
        files = [p for p in _py(RESEARCH) if (RESEARCH / "quant" / "sources") not in p.parents]
        self.assertTrue(files)
        bad = [f"{_rel(p)}: {n}" for p in files for n in _imports(p) if _is(n, EXTERNAL_MODULES)]
        self.assertEqual(bad, [], "research で Neon・LSEG等に直接繋ぐのは research/quant/sources/ だけ")


if __name__ == "__main__":
    unittest.main()
