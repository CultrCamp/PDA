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
    "packages/persistence/src/pda_persistence/emergency/schema.py": "ADR-023 stdlib sqlite3 emergency schema and migration statements",
    "packages/persistence/src/pda_persistence/emergency/store.py": "ADR-023 stdlib sqlite3 emergency PRAGMA and single-writer statements",
    "packages/persistence/src/pda_persistence/emergency/snapshot.py": "ADR-023 stdlib sqlite3 emergency snapshot projection statements",
    "packages/persistence/src/pda_persistence/emergency/journal.py": "ADR-023 stdlib sqlite3 emergency journal and outbox statements",
}

SCAN_DIRS = ("apps", "packages")


def _iter_sources():
    for directory in SCAN_DIRS:
        for path in (ROOT / directory).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            yield path


def _dynamic_sql_kind(node: ast.expr) -> str | None:
    if isinstance(node, ast.JoinedStr):
        return "f-string"
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Add):
            return "concat"
        if isinstance(node.op, ast.Mod):
            return "%"
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        return ".format()"
    return None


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
            if name in {"text", "literal_column"} and node.args:
                dynamic = _dynamic_sql_kind(node.args[0])
                if dynamic is not None:
                    findings.append((node.lineno, f"{name}({dynamic})"))
                else:
                    findings.append((node.lineno, f"{name}()"))
            elif name == "exec_driver_sql":
                dynamic = _dynamic_sql_kind(node.args[0]) if node.args else None
                if dynamic is not None:
                    findings.append((node.lineno, f"exec_driver_sql({dynamic})"))
                else:
                    findings.append((node.lineno, "exec_driver_sql()"))
            elif name == "execute" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    findings.append((node.lineno, "execute(str)"))
                else:
                    dynamic = _dynamic_sql_kind(first)
                    if dynamic is not None:
                        findings.append((node.lineno, f"execute({dynamic})"))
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
