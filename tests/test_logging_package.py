"""Scaffold checks for the stdlib-only pda_logging package (LOG-01)."""

from __future__ import annotations

import ast
import importlib
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "packages" / "logging"
PACKAGE_SRC = PACKAGE_DIR / "src" / "pda_logging"
FORBIDDEN_IMPORTS = {
    "pda_persistence",
    "pda_security",
    "pda_agent_runtime",
    "pda_api",
    "pda_worker",
}
ALLOWED_TOP_LEVEL = sys.stdlib_module_names | {"pda_logging", "__future__"}


def _load_pyproject(path: Path) -> dict[str, object]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _package_sources() -> list[Path]:
    return sorted(
        path
        for path in PACKAGE_SRC.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def test_logging_package_imports_and_ships_py_typed() -> None:
    module = importlib.import_module("pda_logging")
    assert module.__all__ == [
        "ENVELOPE_FIELD_ORDER",
        "SCHEMA_VERSION",
        "EventEnvelope",
        "LogLevel",
        "format_utc_timestamp",
        "normalize_level",
        "parse_level",
    ]
    assert (PACKAGE_SRC / "py.typed").is_file()


def test_logging_package_manifest_has_no_dependencies() -> None:
    data = _load_pyproject(PACKAGE_DIR / "pyproject.toml")
    project = data["project"]
    assert isinstance(project, dict)
    assert project["name"] == "pda-logging"
    assert project["version"] == "1.0.0"
    assert project["requires-python"] == ">=3.15,<3.16"
    assert project["dependencies"] == []
    build_system = data["build-system"]
    assert isinstance(build_system, dict)
    assert build_system["build-backend"] == "uv_build"


def test_logging_package_imports_only_stdlib() -> None:
    paths = _package_sources()
    assert paths
    violations: list[str] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN_IMPORTS or top not in ALLOWED_TOP_LEVEL:
                        violations.append(
                            f"{path.relative_to(ROOT)}:{node.lineno}:{alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                if node.module is None:
                    continue
                top = node.module.split(".")[0]
                if top in FORBIDDEN_IMPORTS or top not in ALLOWED_TOP_LEVEL:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{node.module}"
                    )
    assert violations == []
