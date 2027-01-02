"""Shared prompt manifest loader and packaged prompt asset tests."""

import hashlib
import importlib
import json
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from pda_agent_runtime.character_card import (
    FILL_PROMPT_BUNDLE,
    load_fill_prompt_bundle,
)
from pda_agents.prompt_bundle import PromptBundle, load_prompt_bundle
from pda_memory.calibration import (
    NEUTRAL_PROMPT_BUNDLE,
    load_neutral_prompt_bundle,
)
from pda_providers.vision import (
    VISION_PROMPT_BUNDLE,
    load_vision_prompt_bundle,
)

PROMPT = b"line one\nline two\n"
PROMPT_SHA256 = hashlib.sha256(PROMPT).hexdigest()
ROOT = Path(__file__).resolve().parents[1]


def _manifest(**overrides: object) -> dict[str, Any]:
    data: dict[str, Any] = {
        "role": "test_role",
        "prompt_version": 1,
        "prompt_file": "prompt.md",
        "prompt_sha256": PROMPT_SHA256,
        "input_schema": "TestInput",
        "output_schema": "TestOutput",
        "allowed_tool_classes": [],
        "execution_mode": "llm",
    }
    data.update(overrides)
    return data


def _bundle_dir(
    tmp_path: Path,
    name: str,
    *,
    prompt: bytes = PROMPT,
    manifest: object = None,
) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "prompt.md").write_bytes(prompt)
    data = _manifest() if manifest is None else manifest
    (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    return directory


@pytest.mark.parametrize(
    (
        "loader",
        "bundle",
        "role",
        "input_schema",
        "output_schema",
        "prompt_version",
    ),
    [
        (
            load_fill_prompt_bundle,
            FILL_PROMPT_BUNDLE,
            "character_card_fill",
            "CharacterCardFillInput",
            "CharacterCardFill",
            2,
        ),
        (
            load_neutral_prompt_bundle,
            NEUTRAL_PROMPT_BUNDLE,
            "neutral_calibration",
            "NeutralCalibrationRequest",
            "NeutralCalibrationProposal",
            1,
        ),
        (
            load_vision_prompt_bundle,
            VISION_PROMPT_BUNDLE,
            "vision",
            "VisionRequest",
            "VisionResult",
            1,
        ),
    ],
)
def test_packaged_prompt_bundles_expose_validated_metadata(
    loader: Callable[[], PromptBundle],
    bundle: PromptBundle,
    role: str,
    input_schema: str,
    output_schema: str,
    prompt_version: int,
) -> None:
    loaded = loader()
    assert isinstance(loaded, PromptBundle)
    assert loaded == bundle
    assert loaded.role == role
    assert loaded.prompt_version == prompt_version
    assert loaded.prompt_file == "prompt.md"
    assert (
        loaded.prompt_sha256
        == hashlib.sha256(loaded.prompt_text.encode("utf-8")).hexdigest()
    )
    assert loaded.input_schema == input_schema
    assert loaded.output_schema == output_schema
    assert loaded.allowed_tool_classes == ()
    assert loaded.execution_mode == "llm"
    assert loaded.prompt_text.strip()


def test_valid_manifest_returns_prompt_bundle(tmp_path: Path) -> None:
    directory = _bundle_dir(tmp_path, "valid")
    bundle = load_prompt_bundle(
        directory,
        expected_role="test_role",
        expected_input_schema="TestInput",
        expected_output_schema="TestOutput",
    )
    assert bundle == PromptBundle(
        role="test_role",
        prompt_version=1,
        prompt_file="prompt.md",
        prompt_sha256=PROMPT_SHA256,
        input_schema="TestInput",
        output_schema="TestOutput",
        allowed_tool_classes=(),
        execution_mode="llm",
        prompt_text=PROMPT.decode("utf-8"),
    )


@pytest.mark.parametrize(
    "manifest",
    [
        pytest.param(
            {
                key: value
                for key, value in _manifest().items()
                if key != "prompt_version"
            },
            id="missing-key",
        ),
        pytest.param(_manifest(extra="value"), id="extra-key"),
        pytest.param(_manifest(role="other_role"), id="role-mismatch"),
        pytest.param(_manifest(prompt_version=True), id="bool-version"),
        pytest.param(_manifest(prompt_version=0), id="zero-version"),
        pytest.param(_manifest(prompt_version=-1), id="negative-version"),
        pytest.param(_manifest(prompt_version="1"), id="string-version"),
        pytest.param(_manifest(prompt_file="../prompt.md"), id="parent-traversal"),
        pytest.param(_manifest(prompt_file="sub/prompt.md"), id="slash-path"),
        pytest.param(_manifest(prompt_file="..\\prompt.md"), id="backslash-traversal"),
        pytest.param(_manifest(prompt_file=""), id="empty-file"),
        pytest.param(_manifest(prompt_sha256="0" * 64), id="wrong-digest"),
        pytest.param(
            _manifest(prompt_sha256=PROMPT_SHA256.upper()), id="uppercase-digest"
        ),
        pytest.param(_manifest(prompt_sha256="abc"), id="short-digest"),
        pytest.param(_manifest(prompt_sha256="g" * 64), id="non-hex-digest"),
        pytest.param(_manifest(input_schema=""), id="empty-input-schema"),
        pytest.param(_manifest(output_schema="   "), id="blank-output-schema"),
        pytest.param(
            _manifest(allowed_tool_classes=["server_read"]), id="non-empty-tools"
        ),
        pytest.param(
            _manifest(allowed_tool_classes="server_read"), id="non-list-tools"
        ),
        pytest.param(_manifest(execution_mode="tool"), id="wrong-execution-mode"),
    ],
)
def test_invalid_manifest_is_rejected(tmp_path: Path, manifest: dict[str, Any]) -> None:
    directory = _bundle_dir(tmp_path, "case", manifest=manifest)
    with pytest.raises(ValueError):
        load_prompt_bundle(
            directory,
            expected_role="test_role",
            expected_input_schema="TestInput",
            expected_output_schema="TestOutput",
        )


def test_schema_expectation_mismatch_is_rejected(tmp_path: Path) -> None:
    directory = _bundle_dir(tmp_path, "schema")
    with pytest.raises(ValueError, match="input_schema"):
        load_prompt_bundle(
            directory,
            expected_role="test_role",
            expected_input_schema="OtherInput",
        )
    with pytest.raises(ValueError, match="output_schema"):
        load_prompt_bundle(
            directory,
            expected_role="test_role",
            expected_output_schema="OtherOutput",
        )
    bundle = load_prompt_bundle(directory, expected_role="test_role")
    assert bundle.input_schema == "TestInput"
    assert bundle.output_schema == "TestOutput"


def test_missing_manifest_is_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "missing"
    directory.mkdir()
    with pytest.raises(ValueError, match="cannot read prompt manifest"):
        load_prompt_bundle(directory, expected_role="test_role")


def test_non_mapping_manifest_is_rejected(tmp_path: Path) -> None:
    directory = _bundle_dir(tmp_path, "list", manifest=[])
    with pytest.raises(TypeError):
        load_prompt_bundle(directory, expected_role="test_role")


def test_missing_prompt_file_is_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "no-prompt"
    directory.mkdir()
    (directory / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    with pytest.raises(ValueError, match="cannot read prompt"):
        load_prompt_bundle(directory, expected_role="test_role")


@pytest.mark.parametrize("prompt", [b"", b" \n\t\r\n"])
def test_empty_prompt_is_rejected(tmp_path: Path, prompt: bytes) -> None:
    digest = hashlib.sha256(prompt.replace(b"\r\n", b"\n")).hexdigest()
    directory = _bundle_dir(
        tmp_path,
        "empty",
        prompt=prompt,
        manifest=_manifest(prompt_sha256=digest),
    )
    with pytest.raises(ValueError, match="prompt is empty"):
        load_prompt_bundle(directory, expected_role="test_role")


def test_crlf_prompt_matches_lf_manifest_hash(tmp_path: Path) -> None:
    lf_prompt = b"first line\nsecond line\n"
    crlf_prompt = b"first line\r\nsecond line\r\n"
    digest = hashlib.sha256(lf_prompt).hexdigest()
    directory = _bundle_dir(
        tmp_path,
        "crlf",
        prompt=crlf_prompt,
        manifest=_manifest(prompt_sha256=digest),
    )
    bundle = load_prompt_bundle(directory, expected_role="test_role")
    assert bundle.prompt_text == "first line\nsecond line\n"
    assert bundle.prompt_sha256 == digest


def test_modified_crlf_prompt_fails_hash_verification(tmp_path: Path) -> None:
    lf_prompt = b"first line\nsecond line\n"
    modified = b"first line\r\nsecond line changed\r\n"
    digest = hashlib.sha256(lf_prompt).hexdigest()
    directory = _bundle_dir(
        tmp_path,
        "modified",
        prompt=modified,
        manifest=_manifest(prompt_sha256=digest),
    )
    with pytest.raises(ValueError, match="prompt sha256 does not match manifest"):
        load_prompt_bundle(directory, expected_role="test_role")


def test_gitattributes_pins_lf_for_prompt_assets() -> None:
    lines = {
        line.strip()
        for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "packages/*/src/*/prompts/** text eol=lf" in lines
    assert "packages/agents/src/pda_agents/resources/**/prompt.md text eol=lf" in lines
    assert (
        "packages/agent-runtime/src/pda_agent_runtime/persona/*.md text eol=lf" in lines
    )


@pytest.mark.parametrize(
    ("package", "resource_parts"),
    [
        ("pda_agent_runtime", ("prompts", "character_card_fill")),
        ("pda_memory", ("prompts", "neutral_calibration")),
        ("pda_providers", ("prompts", "vision")),
    ],
)
def test_packaged_prompts_use_lf_line_endings(
    package: str, resource_parts: tuple[str, ...]
) -> None:
    prompt_bytes = files(package).joinpath(*resource_parts, "prompt.md").read_bytes()
    assert b"\r\n" not in prompt_bytes
    assert b"\r" not in prompt_bytes


@pytest.mark.parametrize(
    ("package", "resource_parts", "module_name", "loader"),
    [
        (
            "pda_agent_runtime",
            ("prompts", "character_card_fill"),
            "pda_agent_runtime.character_card",
            load_fill_prompt_bundle,
        ),
        (
            "pda_memory",
            ("prompts", "neutral_calibration"),
            "pda_memory.model",
            load_neutral_prompt_bundle,
        ),
        (
            "pda_providers",
            ("prompts", "vision"),
            "pda_providers.vision",
            load_vision_prompt_bundle,
        ),
    ],
)
def test_manifest_schema_names_resolve_to_owner_package_symbols(
    package: str,
    resource_parts: tuple[str, ...],
    module_name: str,
    loader: Callable[[], PromptBundle],
) -> None:
    manifest = json.loads(
        files(package)
        .joinpath(*resource_parts, "manifest.json")
        .read_text(encoding="utf-8")
    )
    bundle = loader()
    assert manifest["input_schema"] == bundle.input_schema
    assert manifest["output_schema"] == bundle.output_schema
    module = importlib.import_module(module_name)
    for schema_name in (bundle.input_schema, bundle.output_schema):
        symbol = getattr(module, schema_name)
        assert isinstance(symbol, type)
        assert symbol.__module__ == module_name
