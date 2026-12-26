"""Checks the rule in docs/ARCHITECTURE.md: only the UI layer knows about Qt."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"


def imports(file):
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_only_the_ui_and_main_import_qt_or_the_ui():
    checked, offenders = 0, []
    for file in APP.rglob("*.py"):
        inside = file.relative_to(APP)
        if inside.parts[0] in ("ui", "main.py", "__main__.py"):
            continue
        checked += 1
        offenders += [
            f"{inside} imports {name}"
            for name in imports(file)
            if name.startswith(("PySide6", "app.ui"))
        ]
    assert checked >= 8
    assert offenders == []
