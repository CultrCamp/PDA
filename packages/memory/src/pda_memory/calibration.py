"""Neutral-context calibration: isolated prompt, strict parsing and idempotent apply."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from hashlib import sha256
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ValidationError

from pda_memory.model import (
    CalibrationEmotionDelta,
    NeutralCalibrationProposal,
    NeutralCalibrationRecord,
    NeutralCalibrationRequest,
    PersonalityConflict,
)
from pda_memory.store import PersonalityStore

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


def _load_prompt_bundle(directory: Traversable | Path, *, expected_role: str) -> str:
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
        prompt_text = prompt_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read prompt: {exc}") from exc
    if sha256(prompt_bytes).hexdigest() != digest:
        raise ValueError("prompt sha256 does not match manifest")
    if not prompt_text.strip():
        raise ValueError("prompt is empty")
    return prompt_text


def load_neutral_system_prompt(resources: Traversable | Path | None = None) -> str:
    directory = (
        resources
        if resources is not None
        else files("pda_memory").joinpath("prompts", "neutral_calibration")
    )
    return _load_prompt_bundle(directory, expected_role="neutral_calibration")


NEUTRAL_SYSTEM_PROMPT = load_neutral_system_prompt()

_JSON_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class CalibrationInvalid(ValueError):
    """The neutral model returned output that does not satisfy the typed contract."""


def build_neutral_prompt(request: NeutralCalibrationRequest) -> str:
    """Only the user's draft is sent; character prompt, history and emotion are excluded."""
    payload = {
        "tone": request.tone,
        "system_prompt": request.system_prompt,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def parse_calibration_output(text: str) -> NeutralCalibrationProposal:
    stripped = text.strip()
    fenced = _JSON_FENCE.match(stripped)
    if fenced:
        stripped = fenced.group(1).strip()
    try:
        raw: Any = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise CalibrationInvalid("calibration output is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise CalibrationInvalid("calibration output must be a JSON object")
    try:
        proposal = NeutralCalibrationProposal.model_validate(raw)
    except ValidationError as exc:
        raise CalibrationInvalid(
            "calibration output violates the typed contract"
        ) from exc
    if "\x00" in proposal.tone or "\x00" in proposal.system_prompt:
        raise CalibrationInvalid("calibration output contains a null byte")
    return proposal


def _has_emotion_delta(delta: CalibrationEmotionDelta) -> bool:
    return any(
        abs(value) > 1e-9
        for value in (
            delta.valence,
            delta.arousal,
            delta.dominance,
            delta.energy,
            delta.affection,
            delta.familiarity,
        )
    )


class CalibrationService:
    """Runs neutral correction through an injected existing-gateway caller."""

    def __init__(
        self,
        store: PersonalityStore,
        caller: Callable[[str], Awaitable[str]],
        *,
        emotion: Callable[[UUID, CalibrationEmotionDelta, str], Awaitable[str]]
        | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._caller = caller
        self._emotion = emotion
        self._clock = clock or (lambda: datetime.now(UTC))

    async def calibrate(
        self,
        owner_id: UUID,
        character_id: UUID,
        request: NeutralCalibrationRequest,
        *,
        idempotency_key: UUID,
    ) -> NeutralCalibrationRecord:
        now = self._clock()
        request_hash = sha256(request.model_dump_json().encode()).digest()
        record, created = await self._store.begin_calibration(
            owner_id,
            character_id,
            idempotency_key,
            request_hash,
            request,
            now=now,
        )
        if not created:
            return record

        try:
            raw = await self._caller(build_neutral_prompt(request))
        except Exception:  # noqa: BLE001 - provider/cancellation failures preserve state
            return await self._store.finish_calibration(
                record.id,
                status="failed",
                error_code="calibration_call_failed",
                now=self._clock(),
            )
        try:
            proposal = parse_calibration_output(raw)
        except CalibrationInvalid:
            return await self._store.finish_calibration(
                record.id,
                status="failed",
                error_code="invalid_calibration_output",
                now=self._clock(),
            )

        previous_base = None
        if self._emotion is not None and _has_emotion_delta(proposal.emotion):
            history = await self._store.base_history(owner_id, character_id, 1)
            previous_base = history[0] if history else None

        try:
            applied = await self._store.apply_base(
                owner_id,
                character_id,
                request.expected_version,
                proposal.tone,
                proposal.system_prompt,
                editor="neutral_calibration",
                reason=proposal.reason or "neutral calibration",
                trace_id=record.id,
                now=self._clock(),
            )
        except PersonalityConflict as exc:
            code = str(exc) or "personality_version_conflict"
            return await self._store.finish_calibration(
                record.id,
                status="failed",
                error_code=code,
                now=self._clock(),
            )

        emotion_event_id: UUID | None = None
        if self._emotion is not None and _has_emotion_delta(proposal.emotion):
            emotion_event_id = uuid5(
                NAMESPACE_URL, f"pda:neutral-calibration:{record.id}"
            )
            try:
                outcome = await self._emotion(
                    emotion_event_id, proposal.emotion, proposal.reason
                )
            except Exception:  # noqa: BLE001 - emotion failure must be reported, not hidden
                outcome = "emotion_apply_failed"
            if outcome not in {"applied", "duplicate", "temporary"}:
                error_code = outcome if outcome else "emotion_apply_failed"
                try:
                    if (
                        previous_base is not None
                        and applied.character_version is not None
                    ):
                        await self._store.restore_base(
                            owner_id,
                            character_id,
                            previous_base.version,
                            applied.character_version,
                            trace_id=record.id,
                            now=self._clock(),
                        )
                except PersonalityConflict:
                    error_code = "emotion_apply_failed_rollback_failed"
                return await self._store.finish_calibration(
                    record.id,
                    status="failed",
                    proposed_tone=proposal.tone,
                    proposed_system_prompt=proposal.system_prompt,
                    applied_character_version=applied.character_version,
                    applied_base_version=applied.version,
                    error_code=error_code,
                    now=self._clock(),
                )

        return await self._store.finish_calibration(
            record.id,
            status="succeeded",
            proposed_tone=proposal.tone,
            proposed_system_prompt=proposal.system_prompt,
            applied_character_version=applied.character_version,
            applied_base_version=applied.version,
            emotion_event_id=emotion_event_id,
            now=self._clock(),
        )
