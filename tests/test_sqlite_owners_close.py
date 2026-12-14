"""A class that opens SQLite in __init__ is used in a with block, or the connection leaks.

#5 closed leaked NoteStore, GateLog and Ledger connections in three plugins.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _opens_sqlite(cls: ast.ClassDef) -> bool:
    for item in cls.body:
        if isinstance(item, ast.FunctionDef) and item.name == "__init__":
            for node in ast.walk(item):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "connect"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "sqlite3"
                ):
                    return True
    return False


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _sources(root: Path) -> list[Path]:
    return [
        path
        for path in sorted(root.rglob("*.py"))
        if "tests" not in path.relative_to(root).parts and "stage" not in path.relative_to(root).parts
    ]


def find_unclosed(root: Path = ROOT) -> list[str]:
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in _sources(root)}
    owners = {
        node.name
        for tree in trees.values()
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and _opens_sqlite(node)
    }
    hits: list[str] = []
    for path, tree in trees.items():
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _called_name(node) in owners):
                continue
            parent = parents.get(node)
            if isinstance(parent, (ast.withitem, ast.Return)):
                continue
            if isinstance(parent, ast.Assign) and all(isinstance(t, ast.Attribute) for t in parent.targets):
                continue
            if isinstance(parent, ast.Assign) and _entered_later(parent, parents):
                continue
            hits.append(f"{path.relative_to(root)}:{node.lineno} {_called_name(node)}()")
    return hits


def _entered_later(assign: ast.Assign, parents: dict) -> bool:
    names = {t.id for t in assign.targets if isinstance(t, ast.Name)}
    scope = parents.get(assign)
    while scope is not None and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
        scope = parents.get(scope)
    return any(
        isinstance(node, ast.withitem)
        and isinstance(node.context_expr, ast.Name)
        and node.context_expr.id in names
        for node in ast.walk(scope)
    )


def test_sqlite_owners_are_closed_by_with() -> None:
    hits = find_unclosed()
    assert not hits, (
        "These open a SQLite connection that nothing closes. Use 'with Owner(...) as x:', "
        "return it from a factory whose callers use 'with', or keep it on self and close it there: "
        + ", ".join(hits)
    )


def test_finder_flags_a_bare_owner(tmp_path: Path) -> None:
    (tmp_path / "store.py").write_text(
        "import sqlite3\n"
        "class Store:\n"
        "    def __init__(self):\n"
        "        self._conn = sqlite3.connect(':memory:')\n",
        encoding="utf-8",
    )
    (tmp_path / "use.py").write_text(
        "from store import Store\n"
        "def leak():\n"
        "    s = Store()\n"
        "    return s._conn.execute('select 1')\n"
        "def ok():\n"
        "    with Store() as s:\n"
        "        return s\n",
        encoding="utf-8",
    )
    assert find_unclosed(tmp_path) == ["use.py:3 Store()"]
