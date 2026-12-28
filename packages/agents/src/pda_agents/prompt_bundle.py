"""Shared loader for JSON prompt manifests and prompt assets."""

import hashlib
import json
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path

_PROMPT_MANIFEST_KEYS = frozenset(
    {
        "role",
        "prompt_version",
        "prompt_file",
        "prompt_sha256",
        "input_schema",
        "output_schema",
        "allowed_tool_classes",
        "execution_mode",
    }
)
_HEX_DIGITS = frozenset("0123456789abcdef")


@dataclass(frozen=True, slots=True)
class PromptBundle:
    """Validated prompt manifest metadata and normalized prompt text."""

    role: str
    prompt_version: int
    prompt_file: str
    prompt_sha256: str
    input_schema: str
    output_schema: str
    allowed_tool_classes: tuple[str, ...]
    execution_mode: str
    prompt_text: str


def load_prompt_bundle(
    directory: Traversable | Path,
    *,
    expected_role: str,
    expected_input_schema: str | None = None,
    expected_output_schema: str | None = None,
) -> PromptBundle:
    manifest_path = directory.joinpath("manifest.json")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read prompt manifest: {exc}") from exc
    if not isinstance(raw, dict):
        raise TypeError("prompt manifest must be a mapping")
    if set(raw) != _PROMPT_MANIFEST_KEYS:
        raise ValueError("prompt manifest fields are invalid")
    if raw["role"] != expected_role:
        raise ValueError("prompt manifest role mismatch")
    version = raw["prompt_version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("prompt_version must be a positive integer")
    prompt_file = raw["prompt_file"]
    if (
        not isinstance(prompt_file, str)
        or not prompt_file
        or ".." in prompt_file
        or prompt_file != Path(prompt_file).name
        or "/" in prompt_file
        or "\\" in prompt_file
    ):
        raise ValueError("prompt_file must be a plain file name")
    digest = raw["prompt_sha256"]
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in _HEX_DIGITS for character in digest)
    ):
        raise ValueError("prompt_sha256 must be a lowercase hex digest")
    for field in ("input_schema", "output_schema"):
        value = raw[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
    input_schema = raw["input_schema"]
    output_schema = raw["output_schema"]
    if expected_input_schema is not None and input_schema != expected_input_schema:
        raise ValueError("prompt manifest input_schema mismatch")
    if expected_output_schema is not None and output_schema != expected_output_schema:
        raise ValueError("prompt manifest output_schema mismatch")
    tools = raw["allowed_tool_classes"]
    if not isinstance(tools, list) or any(not isinstance(item, str) for item in tools):
        raise ValueError("allowed_tool_classes must be a list of strings")
    if tools:
        raise ValueError("allowed_tool_classes must be empty")
    if raw["execution_mode"] != "llm":
        raise ValueError("execution_mode must be llm")
    prompt_path = directory.joinpath(prompt_file)
    try:
        prompt_bytes = prompt_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"cannot read prompt: {exc}") from exc
    normalized = prompt_bytes.replace(b"\r\n", b"\n")
    try:
        prompt_text = normalized.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"cannot read prompt: {exc}") from exc
    if hashlib.sha256(normalized).hexdigest() != digest:
        raise ValueError("prompt sha256 does not match manifest")
    if not prompt_text.strip():
        raise ValueError("prompt is empty")
    return PromptBundle(
        role=expected_role,
        prompt_version=version,
        prompt_file=prompt_file,
        prompt_sha256=digest,
        input_schema=input_schema,
        output_schema=output_schema,
        allowed_tool_classes=(),
        execution_mode=raw["execution_mode"],
        prompt_text=prompt_text,
    )
