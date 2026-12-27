"""Static guard: application code must not build raw SQL strings (ADR-023).

Alembic migration internals (`migrations/`) are exempt. The allowlist matches
the raw SQL exceptions approved in ADR-023 (2026-12-24 user approval):
declarative `server_default`/partial-index predicates, advisory locks, and
SQLite PRAGMA/schema statements in the isolated slot store.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED = {
    "packages/persistence/src/pda_persistence/schema.py": "DDL server_default and partial-index predicates",
    "packages/persistence/src/pda_persistence/alembic_runner.py": "PostgreSQL advisory lock calls",
    "packages/agent-runtime/src/pda_agent_runtime/llm_slot.py": "SQLite PRAGMA and schema migration statements",
}

SCAN_DIRS = ("apps", "packages")


def _iter_sources():
    for directory in SCAN_DIRS:
        for path in (ROOT / directory).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            yield path


def _find_raw_sql(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    findings: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name == "text" and node.args:
                findings.append((node.lineno, "text()"))
            elif name == "literal_column" and node.args:
                findings.append((node.lineno, "literal_column()"))
            elif name == "exec_driver_sql":
                findings.append((node.lineno, "exec_driver_sql()"))
            elif name == "execute" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    findings.append((node.lineno, "execute(str)"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            pass
    return findings


def test_application_code_has_no_raw_sql() -> None:
    unexpected: list[str] = []
    for path in _iter_sources():
        relative = path.relative_to(ROOT).as_posix()
        findings = _find_raw_sql(path)
        if not findings:
            continue
        if relative in ALLOWED:
            continue
        for lineno, kind in findings:
            unexpected.append(f"{relative}:{lineno} {kind}")
    assert unexpected == [], (
        "raw SQL is banned in application code (ADR-023); "
        "use SQLAlchemy expressions or request an ADR exception:\n"
        + "\n".join(unexpected)
    )


def test_allowlist_only_contains_existing_files() -> None:
    missing = [path for path in ALLOWED if not (ROOT / path).is_file()]
    assert missing == []


def test_find_raw_sql_detects_literal_column(tmp_path: Path) -> None:
    path = tmp_path / "sample.py"
    path.write_text(
        'from sqlalchemy import literal_column\nvalue = literal_column("x")\n',
        encoding="utf-8",
    )
    assert (2, "literal_column()") in _find_raw_sql(path)
