import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WATCHDOG_DIR = ROOT / "apps" / "watchdog"
SOURCE_DIR = WATCHDOG_DIR / "src" / "pda_watchdog"

ALLOWED_THIRD_PARTY_IMPORTS = {"fastapi", "httpx2", "pydantic", "yaml", "uvicorn"}
ALLOWED_THIRD_PARTY_DISTRIBUTIONS = {
    "fastapi",
    "httpx2",
    "pydantic",
    "pyyaml",
    "uvicorn",
}
ALLOWED_FIRST_PARTY = {"pda_watchdog"}
FORBIDDEN_ROOTS = {
    "sqlalchemy",
    "asyncpg",
    "psycopg",
    "redis",
    "aiosmtplib",
    "smtplib",
    "openai",
    "anthropic",
    "litellm",
    "ollama",
}


def _import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                roots.add("pda_watchdog")
            elif node.module is not None:
                roots.add(node.module.split(".", 1)[0])
    return roots


def test_watchdog_sources_only_import_stdlib_allowed_third_party_and_self():
    files = sorted(SOURCE_DIR.glob("*.py"))
    assert len(files) >= 8
    allowed = (
        ALLOWED_THIRD_PARTY_IMPORTS
        | ALLOWED_FIRST_PARTY
        | set(sys.stdlib_module_names)
        | {"__future__"}
    )
    for path in files:
        roots = _import_roots(path)
        assert roots <= allowed, (path.name, sorted(roots - allowed))
        assert not any(root in FORBIDDEN_ROOTS for root in roots)
        assert not any(
            root.startswith("pda_") and root not in ALLOWED_FIRST_PARTY
            for root in roots
        ), path.name


def test_watchdog_pyproject_has_no_home_pg_or_ai_dependencies():
    data = tomllib.loads((WATCHDOG_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "pda-watchdog"
    dependencies = data["project"]["dependencies"]
    names = {
        dependency.split(">=", 1)[0].split("==", 1)[0].split("<", 1)[0].strip()
        for dependency in dependencies
    }
    lowered = {name.lower() for name in names}
    assert lowered <= ALLOWED_THIRD_PARTY_DISTRIBUTIONS
    assert not any(name.startswith("pda-") for name in lowered)
    assert not (lowered & FORBIDDEN_ROOTS)


def test_workspace_registers_watchdog_package_everywhere():
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert root["tool"]["uv"]["sources"]["pda-watchdog"] == {"workspace": True}
    assert "apps/watchdog" in root["tool"]["uv"]["workspace"]["members"]
    assert "apps/watchdog/src" in root["tool"]["pytest"]["ini_options"]["pythonpath"]
    assert "apps/watchdog/src" in root["tool"]["ruff"]["src"]
    assert "apps/watchdog/src" in root["tool"]["ty"]["environment"]["root"]
    assert "pda-watchdog" in root["project"]["dependencies"]

    api = tomllib.loads(
        (ROOT / "apps" / "api" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert "pda-watchdog" in api["project"]["dependencies"]
    assert api["tool"]["uv"]["sources"]["pda-watchdog"] == {"workspace": True}
