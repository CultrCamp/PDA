"""Static boundary checks for the pda_speech domain package (CSI-03)."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEECH_SRC = ROOT / "packages" / "speech" / "src"
FORBIDDEN_IMPORTS = {"pda_providers", "pda_persistence", "pda_api"}


def _speech_sources() -> list[Path]:
    return sorted(SPEECH_SRC.rglob("*.py"))


def test_speech_package_exists_with_expected_modules() -> None:
    paths = _speech_sources()
    assert paths
    names = {path.stem for path in paths}
    assert {
        "__init__",
        "base",
        "profile",
        "registry",
        "text",
        "ir",
        "director",
        "capabilities",
        "templates",
        "compiler",
        "resolver",
    } <= names


def test_speech_package_never_imports_provider_persistence_or_api() -> None:
    violations: list[str] = []
    for path in _speech_sources():
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN_IMPORTS:
                        violations.append(
                            f"{path.relative_to(ROOT)}:{node.lineno}:{alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in FORBIDDEN_IMPORTS:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}:{node.module}"
                    )
    assert violations == []


def _load_pyproject(path: Path) -> dict:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def test_speech_package_manifest() -> None:
    data = _load_pyproject(ROOT / "packages" / "speech" / "pyproject.toml")
    project = data["project"]
    assert project["name"] == "pda-speech"
    assert project["version"] == "1.0.28"
    assert project["requires-python"] == ">=3.15,<3.16"
    assert "pydantic>=2.13,<3" in project["dependencies"]
    assert "pda-emotion" in project["dependencies"]
    assert data["tool"]["uv"]["sources"]["pda-emotion"] == {"workspace": True}
    assert data["build-system"]["build-backend"] == "uv_build"


def test_workspace_registers_speech_package_everywhere() -> None:
    root = _load_pyproject(ROOT / "pyproject.toml")
    assert "pda-speech" in root["project"]["dependencies"]
    assert root["tool"]["uv"]["sources"]["pda-speech"] == {"workspace": True}
    assert "packages/speech" in root["tool"]["uv"]["workspace"]["members"]
    assert "packages/speech/src" in root["tool"]["pytest"]["ini_options"]["pythonpath"]
    assert "packages/speech/src" in root["tool"]["ruff"]["src"]
    assert "packages/speech/src" in root["tool"]["ty"]["environment"]["root"]


def test_api_and_persistence_depend_on_speech_package() -> None:
    for relative in ("apps/api/pyproject.toml", "packages/persistence/pyproject.toml"):
        data = _load_pyproject(ROOT / relative)
        assert "pda-speech" in data["project"]["dependencies"], relative
        assert data["tool"]["uv"]["sources"]["pda-speech"] == {"workspace": True}, (
            relative
        )
