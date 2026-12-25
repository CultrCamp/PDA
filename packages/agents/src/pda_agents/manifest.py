"""Load and validate role manifests and prompt assets."""

import hashlib
from pathlib import Path

import yaml
from pydantic import ValidationError

from pda_agents.roles import AgentRole, coerce_role
from pda_agents.schemas import (
    INPUT_MODELS,
    OUTPUT_MODELS,
    AgentManifest,
    ManifestDocument,
)

DEFAULT_RESOURCES = Path(__file__).resolve().parent / "resources"

ROLE_SCHEMAS: dict[AgentRole, tuple[str, str]] = {
    AgentRole.MAIN: (
        "LLMRequest",
        "LLMTextDelta | LLMToolCallDelta | LLMCompleted",
    ),
    **{
        role: (input_model.__name__, OUTPUT_MODELS[role].__name__)
        for role, input_model in INPUT_MODELS.items()
    },
}


class ManifestInvalid(Exception):
    code = "MANIFEST_INVALID"

    def __init__(self, message: str, *, role: AgentRole | None = None) -> None:
        super().__init__(message)
        self.role = role


def load_manifest(
    role: AgentRole | str,
    *,
    resources: Path | None = None,
) -> AgentManifest:
    resolved = coerce_role(role)
    base = Path(resources) if resources is not None else DEFAULT_RESOURCES
    role_dir = base / resolved.value
    manifest_path = role_dir / "manifest.yaml"
    prompt_path = role_dir / "prompt.md"

    if not manifest_path.is_file():
        raise ManifestInvalid(
            f"missing manifest for role {resolved.value}", role=resolved
        )
    if not prompt_path.is_file():
        raise ManifestInvalid(
            f"missing prompt for role {resolved.value}", role=resolved
        )

    try:
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ManifestInvalid(
            f"cannot read manifest for role {resolved.value}: {error}",
            role=resolved,
        ) from error

    if not isinstance(raw, dict):
        raise ManifestInvalid(
            f"manifest for role {resolved.value} must be a mapping",
            role=resolved,
        )

    try:
        document = ManifestDocument.model_validate(raw)
    except ValidationError as error:
        raise ManifestInvalid(
            f"invalid manifest for role {resolved.value}: "
            f"{error.error_count()} errors",
            role=resolved,
        ) from error

    if document.role is not resolved:
        raise ManifestInvalid(
            f"manifest role {document.role.value} does not match {resolved.value}",
            role=resolved,
        )

    expected_input, expected_output = ROLE_SCHEMAS[resolved]
    if document.input_schema != expected_input:
        raise ManifestInvalid(
            f"unknown input schema for role {resolved.value}: "
            f"{document.input_schema}",
            role=resolved,
        )
    if document.output_schema != expected_output:
        raise ManifestInvalid(
            f"unknown output schema for role {resolved.value}: "
            f"{document.output_schema}",
            role=resolved,
        )

    try:
        prompt_bytes = prompt_path.read_bytes()
        prompt_text = prompt_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ManifestInvalid(
            f"cannot read prompt for role {resolved.value}: {error}",
            role=resolved,
        ) from error

    if not prompt_text.strip():
        raise ManifestInvalid(
            f"prompt for role {resolved.value} is empty", role=resolved
        )

    return AgentManifest(
        role=document.role,
        prompt_version=document.prompt_version,
        input_schema=document.input_schema,
        output_schema=document.output_schema,
        allowed_tool_classes=document.allowed_tool_classes,
        memory_scopes=document.memory_scopes,
        default_priority=document.default_priority,
        priority_overrides=dict(document.priority_overrides),
        timeout_seconds=document.timeout_seconds,
        max_steps=document.max_steps,
        max_tokens=document.max_tokens,
        max_tool_calls=document.max_tool_calls,
        effect_policy=document.effect_policy,
        retry_rules=document.retry_rules,
        execution_mode=document.execution_mode,
        prompt_text=prompt_text,
        prompt_bytes=prompt_bytes,
        prompt_sha256=hashlib.sha256(prompt_bytes).hexdigest(),
    )
