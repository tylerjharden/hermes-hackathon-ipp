"""Prevent duplicated helpers within a plugin, duplicated test harnesses, and dead constants."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = ROOT / "plugins"
_UPPER_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")


def _top_level_functions(path: Path) -> list[ast.FunctionDef]:
    tree = ast.parse(path.read_text(), filename=str(path))
    return [node for node in tree.body if isinstance(node, ast.FunctionDef)]


def test_no_duplicate_helper_functions_within_a_plugin() -> None:
    duplicates: list[str] = []
    for plugin_dir in sorted(p for p in PLUGINS_DIR.iterdir() if p.is_dir()):
        seen_by_name: dict[str, list[str]] = {}
        seen_by_body: dict[str, list[str]] = {}
        for py in sorted(plugin_dir.rglob("*.py")):
            if "tests" in py.parts:
                continue
            rel = str(py.relative_to(ROOT))
            for fn in _top_level_functions(py):
                if fn.name == "main":
                    continue
                seen_by_name.setdefault(fn.name, []).append(rel)
                if len(fn.body) >= 3:
                    body_sig = ast.dump(ast.Module(body=fn.body, type_ignores=[]))
                    seen_by_body.setdefault(body_sig, []).append(f"{rel}:{fn.name}")

        for name, locations in sorted(seen_by_name.items()):
            if len(locations) > 1:
                duplicates.append(
                    f"{plugin_dir.name}: duplicate function {name!r} in {', '.join(locations)}"
                )
        for locations in seen_by_body.values():
            if len(locations) > 1:
                duplicates.append(
                    f"{plugin_dir.name}: identical function bodies in {', '.join(locations)}"
                )

    assert not duplicates, "\n".join(duplicates)


def test_tests_reuse_plugin_loader_helpers() -> None:
    loader = ROOT / "scripts" / "plugin_loader.py"
    exported = {fn.name for fn in _top_level_functions(loader) if not fn.name.startswith("_")}
    redefined: list[str] = []
    for test_file in sorted(PLUGINS_DIR.glob("*/tests/test_*.py")):
        rel = str(test_file.relative_to(ROOT))
        for fn in _top_level_functions(test_file):
            stripped = fn.name.lstrip("_")
            if stripped in exported:
                redefined.append(
                    f"{rel}: redefines {fn.name!r} instead of importing {stripped!r} from scripts/plugin_loader.py"
                )
    assert not redefined, "\n".join(redefined)


def test_no_unused_plugin_constants() -> None:
    unused: list[str] = []
    for plugin_dir in sorted(p for p in PLUGINS_DIR.iterdir() if p.is_dir()):
        defined: list[tuple[str, str]] = []
        used_names: set[str] = set()
        for py in sorted(plugin_dir.rglob("*.py")):
            tree = ast.parse(py.read_text(), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    used_names.add(node.id)
                elif isinstance(node, ast.Attribute):
                    used_names.add(node.attr)
            if "tests" in py.parts:
                continue
            rel = str(py.relative_to(ROOT))
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and _UPPER_RE.fullmatch(target.id):
                            defined.append((rel, target.id))
        for rel, name in defined:
            if name not in used_names:
                unused.append(f"{rel}: unused constant {name}")
    assert not unused, "\n".join(unused)
