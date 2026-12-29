"""AST import-boundary tests enforcing the Lyrica v2 refactor layering rules."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def _imports_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _py_files(subdir: str) -> list[Path]:
    d = SRC / subdir
    if not d.exists():
        return []
    return sorted(p for p in d.rglob("*.py") if p.is_file())


def test_providers_only_import_contract_and_stdlib():
    forbidden_prefixes = (
        "src.matching",
        "src.manager",
        "src.service",
        "src.infra",
        "src.api",
        "src.core",
        "src.validator",
        "src.cache",
        "src.fetch_controller",
        "src.lyrics_core",
        "redis",
    )
    for path in _py_files("providers"):
        if path.name == "contract.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert "AsyncClient(" not in text, f"{path}: providers must not create httpx.AsyncClient"
        assert "os.getenv" not in text and "os.environ" not in text, (
            f"{path}: providers must not read environment variables directly"
        )
        for mod in _imports_in(path):
            assert not mod.startswith(forbidden_prefixes), (
                f"{path}: forbidden import {mod!r} inside src/providers/"
            )


def test_infra_does_not_import_higher_layers():
    forbidden = ("src.api", "src.service", "src.manager", "src.providers", "src.matching")
    for path in _py_files("infra"):
        for mod in _imports_in(path):
            assert not mod.startswith(forbidden), f"{path}: forbidden import {mod!r} inside src/infra/"


def test_manager_does_not_import_service_or_api():
    forbidden = ("src.service", "src.api")
    for path in _py_files("manager"):
        for mod in _imports_in(path):
            assert not mod.startswith(forbidden), f"{path}: forbidden import {mod!r} inside src/manager/"


def test_service_does_not_import_api():
    for path in _py_files("service"):
        for mod in _imports_in(path):
            assert not mod.startswith("src.api"), f"{path}: forbidden import {mod!r} inside src/service/"
