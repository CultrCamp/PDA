"""Character and memory boundary checks for emergency operation and restore.

Issue #55 (CSI-12): emergency snapshots, backups and restores must keep the
global single active character, its 1:1:1 Live2D/personality/voice binding,
memory scope and provenance, tombstone non-revival and config version
consistency.  Transient audio, timing and staging media must never enter a
snapshot, a journal or a replay.

This module is pure validation: it reads records only through the injected
loader (by default ``SnapshotProjector.load_snapshot``) and never builds SQL.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, Literal

from pda_persistence.emergency.backup import BackupManifest
from pda_persistence.emergency.schema import EmergencyMeta
from pda_persistence.emergency.snapshot import (
    FORBIDDEN_PAYLOAD_KEYS,
    TRANSIENT_MEDIA_ENTITIES,
    SnapshotProjector,
    SnapshotRecord,
)
from pda_persistence.emergency.store import EmergencyStore

type BackupPackageKind = Literal["personal_backup", "default_settings_package"]

_SECRET_REF_PATTERN = re.compile(
    r"^(?:secret|ref|vault|env|provider-secret)://[A-Za-z0-9._:/-]+$"
)
_CHARACTER_ENTITY_TYPES: frozenset[str] = frozenset(
    {"character", "character_bundle", "active_character"}
)
_MEMORY_ENTITY_TYPES: frozenset[str] = frozenset(
    {"memory", "memory_item", "memory_revision"}
)
_EXPERIENCE_ENTITY_TYPES: frozenset[str] = frozenset(
    {"experience", "experience_item", "character_experience"}
)
_EMOTION_ENTITY_TYPES: frozenset[str] = frozenset({"emotion", "emotion_state"})
_RELATIONSHIP_ENTITY_TYPES: frozenset[str] = frozenset(
    {"relationship", "relationships"}
)
_CONFIG_VERSION_ENTITY_TYPES: frozenset[str] = frozenset(
    {
        "config",
        "settings",
        "owner_settings",
        "character",
        "character_bundle",
        "active_character",
    }
)
_DEFAULT_PACKAGE_FORBIDDEN: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("memories", "memory", "memory_items", "memory_records"),
        "default_package_contains_memory",
    ),
    (
        (
            "experiences",
            "experience",
            "emotions",
            "emotion",
            "emotion_state",
            "relationships",
            "relationship",
            "conversations",
            "conversation",
            "character_bundle",
            "character_bundles",
            "characters",
            "character",
            "active_character",
        ),
        "default_package_contains_experience",
    ),
    (
        (
            "credentials",
            "credential",
            "secrets",
            "secret_values",
            "api_keys",
            "tokens",
        ),
        "default_package_contains_credentials",
    ),
)
_LIVE_CONTENT_KEYS: tuple[str, ...] = ("content", "summary", "text", "payload", "value")
_EXPLICIT_BINDING_KEYS: tuple[str, ...] = (
    "live2d_asset_ref",
    "personality_version",
    "voice_binding_ref",
    "live2d",
    "personality",
    "voice",
)


@dataclass(frozen=True, slots=True)
class CharacterBindingProjection:
    character_id: str
    bundle_version: int = 1
    active_epoch: int = 0
    live2d_asset_ref: str = ""
    personality_version: str = ""
    voice_binding_ref: str = ""
    secret_ref: str | None = None
    config_version: str = ""


@dataclass(frozen=True, slots=True)
class MemoryScopeRecord:
    memory_id: str
    scope_kind: Literal["owner_shared", "character"]
    character_id: str | None = None
    provenance_character_id: str | None = None
    tombstoned: bool = False


@dataclass(frozen=True, slots=True)
class BoundaryCheckReport:
    ok: bool
    violations: tuple[str, ...]
    checked_bindings: int = 0
    checked_memories: int = 0
    package_kind: BackupPackageKind = "personal_backup"


@dataclass(frozen=True, slots=True)
class CharacterDegradationDecision:
    action: Literal["allow", "block_switch", "text_only_fallback"]
    reason: str
    active_character_id: str | None
    allow_silent_character_switch: Literal[False] = False
    allow_unconfigured_voice: Literal[False] = False

    def __post_init__(self) -> None:
        if self.allow_silent_character_switch or self.allow_unconfigured_voice:
            raise ValueError(
                "character degradation never allows silent switches or "
                "unconfigured voices"
            )


def expected_config_version(manifest: BackupManifest) -> str:
    """Return the config version a restored emergency snapshot must match."""
    return (
        f"emergency-schema:{manifest.emergency_schema_version}:"
        f"secrets:{manifest.secret_generation}"
    )


def evaluate_character_degradation(
    *,
    active: CharacterBindingProjection | None,
    requested_character_id: str | None,
    policy_fresh: bool,
    settings_fresh: bool,
    ownership_fresh: bool,
    available_assets: frozenset[str] | None,
    voice_configured: bool,
) -> CharacterDegradationDecision:
    """Decide whether emergency operation may keep the active character."""
    active_id = active.character_id if active is not None else None

    def block(reason: str) -> CharacterDegradationDecision:
        return CharacterDegradationDecision(
            action="block_switch",
            reason=reason,
            active_character_id=active_id,
        )

    def text_only(reason: str) -> CharacterDegradationDecision:
        return CharacterDegradationDecision(
            action="text_only_fallback",
            reason=reason,
            active_character_id=active_id,
        )

    if not policy_fresh:
        return block("stale_policy")
    if not settings_fresh:
        return block("stale_settings")
    if not ownership_fresh:
        return block("stale_ownership")
    if active is None:
        return block("no_active_character")
    if (
        requested_character_id is not None
        and requested_character_id != active.character_id
    ):
        return block("character_switch_blocked")
    if not active.live2d_asset_ref:
        return text_only("live2d_asset_missing")
    if available_assets is not None and active.live2d_asset_ref not in available_assets:
        return text_only("live2d_asset_missing")
    if not voice_configured or not active.voice_binding_ref:
        return text_only("voice_unconfigured")
    if (
        available_assets is not None
        and active.voice_binding_ref not in available_assets
    ):
        return text_only("voice_unconfigured")
    return CharacterDegradationDecision(
        action="allow",
        reason="ok",
        active_character_id=active.character_id,
    )


def _as_mapping(value: object) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    return None


def _items(payload: Mapping[str, Any], *names: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for name in names:
        if name not in payload:
            continue
        value = payload[name]
        if isinstance(value, (list, tuple)):
            for item in value:
                converted = _as_mapping(item)
                if converted is not None:
                    result.append(converted)
        else:
            converted = _as_mapping(value)
            if converted is not None:
                result.append(converted)
    return result


def _text(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _explicit_config_version(
    record: Mapping[str, Any],
) -> tuple[bool, str | None]:
    """Return whether a record declares a config version and its valid text.

    Production-shaped snapshot records omit the synthetic ``config_version``
    field; presence is tracked separately from validity so an explicitly empty
    or non-string value is still rejected while omission is allowed.
    """
    for key in ("config_version", "cfg_version"):
        if key in record:
            raw = record[key]
            if isinstance(raw, str):
                text = raw.strip()
                if text:
                    return True, text
            return True, None
    return False, None


def _flag(value: object) -> bool:
    return bool(value) if value is not None else False


def _part_text(part: Mapping[str, Any] | None, keys: Sequence[str]) -> str | None:
    if part is None:
        return None
    for key in keys:
        value = _text(part.get(key))
        if value is not None:
            return value
    return None


def _forbidden_keys_present(value: object) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in FORBIDDEN_PAYLOAD_KEYS:
                return True
            if _forbidden_keys_present(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_forbidden_keys_present(item) for item in value)
    return False


def _has_transient_media(payload: Mapping[str, Any]) -> bool:
    for key, value in payload.items():
        if key in TRANSIENT_MEDIA_ENTITIES and _flag(value):
            return True
    if _flag(payload.get("transient_media")):
        return True
    for value in payload.values():
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item in TRANSIENT_MEDIA_ENTITIES:
                    return True
                mapping = _as_mapping(item)
                if mapping is None:
                    continue
                entity_type = _text(
                    mapping.get("entity_type")
                    or mapping.get("type")
                    or mapping.get("kind")
                )
                if entity_type in TRANSIENT_MEDIA_ENTITIES:
                    return True
    return False


def _has_live_content(item: Mapping[str, Any]) -> bool:
    return any(_flag(item.get(key)) for key in _LIVE_CONTENT_KEYS)


def _has_explicit_binding_keys(item: Mapping[str, Any]) -> bool:
    return any(key in item for key in _EXPLICIT_BINDING_KEYS)


def _is_activation_binding(item: Mapping[str, Any]) -> bool:
    """Return whether a character record is a production activation binding.

    Production ``character.changed`` outbox payloads carry activation
    semantics (``bundle_version``, ``persona_id``, ``generation_id`` and
    ``epoch``/``active_version``) without the synthetic 1:1:1 Live2D,
    personality and voice refs used by backup fixtures.  Any record that
    declares an explicit binding key still requires the complete 1:1:1
    binding.
    """
    if _has_explicit_binding_keys(item):
        return False
    if item.get("bundle_version") is None:
        return False
    if _text(item.get("persona_id")) is None:
        return False
    if _text(item.get("generation_id")) is None:
        return False
    return (
        item.get("active_epoch") is not None
        or item.get("epoch") is not None
        or item.get("active_version") is not None
    )


def _activation_epoch(item: Mapping[str, Any]) -> object:
    for key in ("active_epoch", "epoch", "active_version"):
        value = item.get(key)
        if value is not None:
            return value
    return None


def _epoch_key(value: object) -> tuple[int, int, str]:
    if isinstance(value, bool):
        return (0, 0, str(value))
    if isinstance(value, int):
        return (1, value, "")
    if isinstance(value, float) and value.is_integer():
        return (1, int(value), "")
    text = _text(value)
    if text is None:
        return (0, 0, "")
    try:
        return (1, int(text), "")
    except ValueError:
        return (0, 0, text)


def _validate_default_package(payload: Mapping[str, Any]) -> BoundaryCheckReport:
    violations: list[str] = []
    seen: set[str] = set()

    def add(code: str) -> None:
        if code not in seen:
            seen.add(code)
            violations.append(code)

    for names, code in _DEFAULT_PACKAGE_FORBIDDEN:
        for name in names:
            if name in payload and _flag(payload[name]):
                add(code)
                break
    if _forbidden_keys_present(payload):
        add("default_package_contains_credentials")
    return BoundaryCheckReport(
        ok=not violations,
        violations=tuple(violations),
        checked_bindings=0,
        checked_memories=0,
        package_kind="default_settings_package",
    )


def _validate_personal_backup(
    payload: Mapping[str, Any],
    *,
    expected_cfg_version: str | None,
    asset_ids: frozenset[str] | None,
) -> BoundaryCheckReport:
    violations: list[str] = []
    seen: set[str] = set()

    def add(code: str) -> None:
        if code not in seen:
            seen.add(code)
            violations.append(code)

    deleted_character_ids: set[str] = set()
    tombstoned_memory_ids: set[str] = set()
    for raw in _as_list(payload.get("deleted_character_ids")):
        text = _text(raw)
        if text is not None:
            deleted_character_ids.add(text)
    for tomb in _items(payload, "tombstones"):
        entity_type = _text(tomb.get("entity_type"))
        if entity_type in _CHARACTER_ENTITY_TYPES:
            character_id = _text(tomb.get("character_id") or tomb.get("entity_id"))
            if character_id is not None:
                deleted_character_ids.add(character_id)
        elif entity_type in _MEMORY_ENTITY_TYPES | _EXPERIENCE_ENTITY_TYPES:
            memory_id = _text(
                tomb.get("entity_id") or tomb.get("memory_id") or tomb.get("id")
            )
            if memory_id is not None:
                tombstoned_memory_ids.add(memory_id)

    characters = _items(payload, "characters", "bindings")
    for bundle in _items(payload, "character_bundle", "character_bundles"):
        if _looks_like_binding(bundle):
            characters.append(bundle)

    checked_bindings = len(characters)
    known_character_ids: set[str] = set()
    active_ids: set[str] = set()
    epochs: list[object] = []
    activation_epochs: list[tuple[str, object]] = []
    config_versions: list[str] = []

    top_active_id = _text(payload.get("active_character_id"))
    if top_active_id is not None:
        active_ids.add(top_active_id)
    top_epoch = payload.get("active_epoch")
    if top_epoch is not None:
        epochs.append(top_epoch)

    for item in characters:
        character_id = _text(item.get("character_id") or item.get("id"))
        activation_binding = _is_activation_binding(item)
        tombstoned = (
            _flag(item.get("tombstoned"))
            or _flag(item.get("tombstone"))
            or _flag(item.get("deleted"))
        )
        parts: dict[str, dict[str, Any]] = {}
        for part_name in ("live2d", "personality", "voice"):
            part = _as_mapping(item.get(part_name))
            if part is not None:
                parts[part_name] = part
                part_owner = _text(
                    part.get("character_id") or part.get("owner_character_id")
                )
                if (
                    part_owner is not None
                    and character_id is not None
                    and part_owner != character_id
                ):
                    add("binding_owner_mismatch")
        for owner_field in (
            "live2d_character_id",
            "personality_character_id",
            "voice_character_id",
        ):
            owner = _text(item.get(owner_field))
            if owner is not None and character_id is not None and owner != character_id:
                add("binding_owner_mismatch")

        live2d_ref = _text(item.get("live2d_asset_ref")) or _part_text(
            parts.get("live2d"),
            ("asset_ref", "asset_id", "model_id", "rig_path", "ref", "id"),
        )
        personality_version = _text(item.get("personality_version")) or _part_text(
            parts.get("personality"),
            ("personality_version", "version", "core_version"),
        )
        voice_ref = _text(item.get("voice_binding_ref")) or _part_text(
            parts.get("voice"),
            (
                "voice_binding_ref",
                "binding_ref",
                "asset_ref",
                "asset_id",
                "ref",
                "voice",
                "model_id",
            ),
        )
        secret_ref = item.get("secret_ref")
        has_config_version, config_version = _explicit_config_version(item)
        if has_config_version:
            if config_version is None:
                add("config_version_missing")
            else:
                config_versions.append(config_version)

        if character_id is None:
            add("binding_incomplete")
        else:
            if character_id in known_character_ids:
                add("binding_owner_mismatch")
            if tombstoned:
                deleted_character_ids.add(character_id)
            else:
                known_character_ids.add(character_id)
            if not activation_binding and (
                live2d_ref is None or personality_version is None or voice_ref is None
            ):
                add("binding_incomplete")
            is_active = (
                _flag(item.get("active")) or _flag(item.get("is_active"))
            ) and not tombstoned
            if is_active:
                active_ids.add(character_id)
            if tombstoned and (
                _flag(item.get("active")) or _flag(item.get("is_active"))
            ):
                add("memory_resurrection")
            if activation_binding:
                if not tombstoned:
                    activation_epochs.append((character_id, _activation_epoch(item)))
            else:
                epoch = item.get("active_epoch")
                if epoch is not None:
                    epochs.append(epoch)
            if secret_ref is not None:
                secret_text = _text(secret_ref)
                if secret_text is None or not _SECRET_REF_PATTERN.fullmatch(
                    secret_text
                ):
                    add("raw_secret_in_binding")
            if _forbidden_keys_present(item):
                add("raw_secret_in_binding")
            if asset_ids is not None:
                if live2d_ref is not None and live2d_ref not in asset_ids:
                    add("live2d_asset_missing")
                voice_asset = _text(item.get("voice_asset_ref")) or _part_text(
                    parts.get("voice"), ("asset_ref", "asset_id")
                )
                if (
                    voice_ref is not None
                    and voice_ref not in asset_ids
                    and (voice_asset is None or voice_asset not in asset_ids)
                ):
                    add("voice_asset_missing")

    separate_active_present = top_active_id is not None or _flag(
        payload.get("active_character_record")
    )
    if not active_ids and not separate_active_present and activation_epochs:
        max_epoch_key = max(_epoch_key(epoch) for _, epoch in activation_epochs)
        candidates = {
            character_id
            for character_id, epoch in activation_epochs
            if _epoch_key(epoch) == max_epoch_key
        }
        active_ids.update(candidates)
        epochs.extend(
            epoch
            for _, epoch in activation_epochs
            if _epoch_key(epoch) == max_epoch_key
        )

    for active_id in active_ids:
        if active_id not in known_character_ids:
            if active_id in deleted_character_ids:
                add("memory_resurrection")
            else:
                add("binding_incomplete")

    memory_items = _items(payload, "memories", "memory", "memory_items")
    checked_memories = len(memory_items)
    live_memory_ids: set[str] = set()
    character_scoped_present = bool(known_character_ids) or any(
        _flag(item.get("character_id")) or _flag(item.get("scope_kind") == "character")
        for item in memory_items
    )

    for item in memory_items:
        memory_id = _text(
            item.get("memory_id") or item.get("id") or item.get("entity_id")
        )
        scope_kind = _text(item.get("scope_kind") or item.get("scope"))
        character_id = _text(item.get("character_id"))
        provenance = _text(
            item.get("provenance_character_id")
            or item.get("source_character_id")
            or item.get("origin_character_id")
        )
        tombstoned = (
            _flag(item.get("tombstoned"))
            or _flag(item.get("tombstone"))
            or _flag(item.get("deleted"))
        )
        if memory_id is not None:
            if tombstoned:
                tombstoned_memory_ids.add(memory_id)
            else:
                live_memory_ids.add(memory_id)
        if scope_kind == "character":
            if character_id is None:
                add("memory_character_id_missing")
            if (
                provenance is not None
                and character_id is not None
                and provenance != character_id
            ):
                add("cross_character_memory_leak")
            if _flag(item.get("character_id")) or _flag(
                item.get("scope_kind") == "character"
            ):
                character_scoped_present = True
        elif scope_kind == "owner_shared":
            if character_id is not None or provenance is not None:
                add("memory_scope_inconsistent")
        else:
            add("memory_scope_inconsistent")
        if tombstoned and _has_live_content(item):
            add("memory_resurrection")
        if _flag(item.get("resurrected")) or _flag(item.get("revived")):
            add("memory_resurrection")
        if character_id is not None and character_id in deleted_character_ids:
            add("character_memory_of_deleted_character")
        if provenance is not None and provenance in deleted_character_ids:
            add("character_memory_of_deleted_character")
        if _forbidden_keys_present(item):
            add("raw_secret_in_binding")
    if tombstoned_memory_ids & live_memory_ids:
        add("memory_resurrection")

    for item in _items(payload, "experiences", "experience"):
        scope_kind = _text(item.get("scope_kind") or item.get("scope"))
        character_id = _text(item.get("character_id") or item.get("owner_character_id"))
        provenance = _text(
            item.get("provenance_character_id")
            or item.get("source_character_id")
            or item.get("origin_character_id")
        )
        tombstoned = (
            _flag(item.get("tombstoned"))
            or _flag(item.get("tombstone"))
            or _flag(item.get("deleted"))
        )
        character_scoped_present = character_scoped_present or bool(character_id)
        if scope_kind is not None and scope_kind != "character":
            add("shared_character_state_forbidden")
        if character_id is None:
            add("cross_character_experience_leak")
        if (
            provenance is not None
            and character_id is not None
            and provenance != character_id
        ):
            add("cross_character_experience_leak")
        if character_id is not None and character_id in deleted_character_ids:
            add("character_memory_of_deleted_character")
        if tombstoned and _has_live_content(item):
            add("memory_resurrection")
        if _forbidden_keys_present(item):
            add("raw_secret_in_binding")

    for names in (
        ("emotions", "emotion", "emotion_state"),
        ("relationships", "relationship"),
        ("conversations", "conversation"),
    ):
        for item in _items(payload, *names):
            scope_kind = _text(item.get("scope_kind") or item.get("scope"))
            character_id = _text(item.get("character_id"))
            provenance = _text(
                item.get("provenance_character_id")
                or item.get("source_character_id")
                or item.get("origin_character_id")
            )
            tombstoned = (
                _flag(item.get("tombstoned"))
                or _flag(item.get("tombstone"))
                or _flag(item.get("deleted"))
            )
            character_scoped_present = character_scoped_present or bool(character_id)
            if scope_kind is not None and scope_kind != "character":
                add("shared_character_state_forbidden")
            if character_id is None:
                add("shared_character_state_forbidden")
            if (
                provenance is not None
                and character_id is not None
                and provenance != character_id
            ):
                add("cross_character_experience_leak")
            if character_id is not None and character_id in deleted_character_ids:
                add("character_memory_of_deleted_character")
            if tombstoned and _has_live_content(item):
                add("memory_resurrection")
            if _forbidden_keys_present(item):
                add("raw_secret_in_binding")

    if _flag(payload.get("shared_character_state")):
        add("shared_character_state_forbidden")

    if len(active_ids) > 1:
        add("multiple_active_characters")
    if not active_ids and character_scoped_present:
        add("active_epoch_mismatch")
    if len({str(epoch) for epoch in epochs}) > 1:
        add("active_epoch_mismatch")

    top_has_config_version, top_config_version = _explicit_config_version(payload)
    if top_has_config_version:
        if top_config_version is None:
            add("config_version_missing")
        else:
            config_versions.append(top_config_version)
    for raw in _as_list(payload.get("config_versions")):
        text = _text(raw)
        if text is not None:
            config_versions.append(text)
        else:
            add("config_version_missing")
    for key in ("config", "settings", "owner_settings"):
        mapping = _as_mapping(payload.get(key))
        if mapping is not None:
            has_config_version, config_version = _explicit_config_version(mapping)
            if has_config_version:
                if config_version is None:
                    add("config_version_missing")
                else:
                    config_versions.append(config_version)

    if (
        expected_cfg_version is not None
        and any(version != expected_cfg_version for version in config_versions)
    ) or len(set(config_versions)) > 1:
        add("config_version_mismatch")

    if _has_transient_media(payload):
        add("transient_media_in_snapshot")

    if _flag(payload.get("credentials")):
        add("raw_secret_in_binding")
    if _forbidden_keys_present(payload):
        add("raw_secret_in_binding")

    return BoundaryCheckReport(
        ok=not violations,
        violations=tuple(violations),
        checked_bindings=checked_bindings,
        checked_memories=checked_memories,
        package_kind="personal_backup",
    )


def _as_list(value: object) -> list[object]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _looks_like_binding(item: Mapping[str, Any]) -> bool:
    if _text(item.get("character_id") or item.get("id")) is not None:
        return True
    return any(
        key in item
        for key in (
            "live2d",
            "personality",
            "voice",
            "live2d_asset_ref",
            "personality_version",
            "voice_binding_ref",
        )
    )


def validate_package_boundary(
    package_kind: BackupPackageKind,
    payload: Mapping[str, Any],
    *,
    expected_cfg_version: str | None = None,
    asset_ids: frozenset[str] | None = None,
) -> BoundaryCheckReport:
    """Validate a settings package or personal backup against CSI-12 rules."""
    if package_kind == "default_settings_package":
        return _validate_default_package(payload)
    if package_kind != "personal_backup":
        raise ValueError(f"unknown backup package kind: {package_kind}")
    return _validate_personal_backup(
        payload,
        expected_cfg_version=expected_cfg_version,
        asset_ids=asset_ids,
    )


def payload_from_snapshot_records(
    records: Iterable[SnapshotRecord],
) -> dict[str, Any]:
    """Project encrypted snapshot records into the boundary payload shape."""
    payload: dict[str, Any] = {
        "characters": [],
        "memories": [],
        "experiences": [],
        "emotions": [],
        "relationships": [],
        "conversations": [],
        "transient_media": [],
    }
    characters_by_id: dict[str, dict[str, Any]] = {}
    deleted_character_ids: set[str] = set()
    config_versions: list[str] = []
    config_version_invalid = False
    has_active_character_record = False

    for record in records:
        entity_type = record.entity_type
        data = dict(record.payload or {})
        if entity_type in TRANSIENT_MEDIA_ENTITIES:
            payload["transient_media"].append(entity_type)
            continue
        if entity_type == "settings":
            declared_package_kind = _text(data.get("package_kind"))
            if declared_package_kind is not None:
                payload["package_kind"] = declared_package_kind
        if entity_type in _CONFIG_VERSION_ENTITY_TYPES:
            has_config_version, config_version = _explicit_config_version(data)
            if has_config_version:
                if config_version is None:
                    config_version_invalid = True
                else:
                    config_versions.append(config_version)
        if entity_type in _CHARACTER_ENTITY_TYPES:
            character_id = _text(
                data.get("character_id")
                or data.get("active_character_id")
                or data.get("id")
            )
            if character_id is None:
                character_id = _text(record.character_id) or _text(record.entity_id)
            if character_id is None:
                continue
            tombstoned = (
                record.tombstone
                or _flag(data.get("tombstoned"))
                or _flag(data.get("deleted"))
            )
            if tombstoned:
                deleted_character_ids.add(character_id)
            existing_entry = characters_by_id.get(character_id)
            if existing_entry is None:
                entry: dict[str, Any] = {
                    "character_id": character_id,
                    "active": False,
                    "tombstoned": False,
                }
                characters_by_id[character_id] = entry
            else:
                entry = existing_entry
            _set_if_missing(
                entry,
                "bundle_version",
                data.get("bundle_version", data.get("version", record.entity_version)),
            )
            _set_if_missing(
                entry, "active_epoch", data.get("active_epoch", data.get("epoch"))
            )
            _set_if_missing(entry, "live2d_asset_ref", data.get("live2d_asset_ref"))
            _set_if_missing(
                entry, "personality_version", data.get("personality_version")
            )
            _set_if_missing(entry, "voice_binding_ref", data.get("voice_binding_ref"))
            _set_if_missing(entry, "secret_ref", data.get("secret_ref"))
            _set_if_missing(entry, "persona_id", data.get("persona_id"))
            _set_if_missing(entry, "generation_id", data.get("generation_id"))
            _set_if_missing(entry, "active_version", data.get("active_version"))
            has_config_version, config_version = _explicit_config_version(data)
            if has_config_version and "config_version" not in entry:
                entry["config_version"] = (
                    config_version if config_version is not None else ""
                )
            for part_name in ("live2d", "personality", "voice"):
                part = _as_mapping(data.get(part_name))
                if part is not None:
                    entry[part_name] = part
            if entity_type == "active_character":
                has_active_character_record = True
            if tombstoned:
                entry["tombstoned"] = True
                entry["active"] = False
            elif (
                entity_type == "active_character"
                or _flag(data.get("active"))
                or _flag(data.get("is_active"))
            ):
                entry["active"] = True
            continue
        if entity_type in _MEMORY_ENTITY_TYPES:
            item: dict[str, Any] = {
                "memory_id": record.entity_id,
                "scope_kind": record.scope_kind,
                "character_id": (
                    record.character_id
                    if record.character_id is not None
                    else data.get("character_id")
                ),
                "provenance_character_id": data.get(
                    "provenance_character_id",
                    data.get("source_character_id", data.get("origin_character_id")),
                ),
                "tombstoned": (
                    record.tombstone
                    or _flag(data.get("tombstoned"))
                    or _flag(data.get("tombstone"))
                ),
            }
            if _flag(data.get("experience")) or _text(data.get("kind")) == "experience":
                item["experience_id"] = record.entity_id
                payload["experiences"].append(item)
            else:
                for key in _LIVE_CONTENT_KEYS:
                    if data.get(key):
                        item[key] = data[key]
                if _flag(data.get("resurrected")) or _flag(data.get("revived")):
                    item["resurrected"] = True
                payload["memories"].append(item)
            continue
        if entity_type in _EXPERIENCE_ENTITY_TYPES:
            experience_item: dict[str, Any] = {
                "experience_id": record.entity_id,
                "scope_kind": record.scope_kind,
                "character_id": (
                    record.character_id
                    if record.character_id is not None
                    else data.get("character_id")
                ),
                "provenance_character_id": data.get(
                    "provenance_character_id",
                    data.get("source_character_id", data.get("origin_character_id")),
                ),
                "tombstoned": record.tombstone or _flag(data.get("tombstoned")),
            }
            for key in _LIVE_CONTENT_KEYS:
                if data.get(key):
                    experience_item[key] = data[key]
            payload["experiences"].append(experience_item)
            continue
        if entity_type in _EMOTION_ENTITY_TYPES:
            payload["emotions"].append(_state_item(record, data, "emotion_id"))
            continue
        if entity_type in _RELATIONSHIP_ENTITY_TYPES:
            payload["relationships"].append(
                _state_item(record, data, "relationship_id")
            )
            continue
        if entity_type == "conversation":
            payload["conversations"].append(
                _state_item(record, data, "conversation_id")
            )
            continue

    payload["characters"] = list(characters_by_id.values())
    if has_active_character_record:
        payload["active_character_record"] = True
    if deleted_character_ids:
        payload["deleted_character_ids"] = sorted(deleted_character_ids)
    unique_versions = sorted(set(config_versions))
    if config_version_invalid:
        payload["config_version"] = ""
    elif len(unique_versions) == 1:
        payload["config_version"] = unique_versions[0]
    elif len(unique_versions) > 1:
        payload["config_versions"] = unique_versions
    return payload


def _state_item(
    record: SnapshotRecord, data: Mapping[str, Any], id_key: str
) -> dict[str, Any]:
    item: dict[str, Any] = {
        id_key: record.entity_id,
        "scope_kind": record.scope_kind,
        "character_id": (
            record.character_id
            if record.character_id is not None
            else data.get("character_id")
        ),
        "provenance_character_id": data.get(
            "provenance_character_id",
            data.get("source_character_id", data.get("origin_character_id")),
        ),
        "tombstoned": record.tombstone or _flag(data.get("tombstoned")),
    }
    for key in _LIVE_CONTENT_KEYS:
        if data.get(key):
            item[key] = data[key]
    return item


def _set_if_missing(entry: dict[str, Any], key: str, value: object) -> None:
    if entry.get(key) in (None, "") and value not in (None, ""):
        entry[key] = value


class CharacterBoundaryVerifier:
    """Restore-time ``BoundaryVerifier`` for character and memory boundaries."""

    def __init__(
        self,
        store: EmergencyStore | None = None,
        *,
        records_loader: Callable[[], Sequence[SnapshotRecord]] | None = None,
        asset_ids: frozenset[str] | None = None,
    ) -> None:
        if records_loader is None and store is None:
            raise ValueError("store or records_loader is required")
        if records_loader is not None:
            self._records_loader = records_loader
        else:
            resolved_store = store
            if resolved_store is None:
                raise ValueError("store or records_loader is required")
            self._records_loader = lambda: SnapshotProjector(
                resolved_store
            ).load_snapshot()
        self._asset_ids = asset_ids
        self.last_report: BoundaryCheckReport | None = None

    def verify(
        self,
        manifest: BackupManifest,
        restored_meta: EmergencyMeta | Mapping[str, Any],
    ) -> bool:
        try:
            schema_version = (
                restored_meta.get("schema_version")
                if isinstance(restored_meta, Mapping)
                else None
            )
            if schema_version != manifest.emergency_schema_version:
                self.last_report = BoundaryCheckReport(
                    ok=False,
                    violations=("emergency_schema_version_mismatch",),
                    package_kind="personal_backup",
                )
                return False
            records = list(self._records_loader())
            payload = payload_from_snapshot_records(records)
            package_kind = self._resolve_package_kind(manifest, payload)
            if package_kind is None:
                self.last_report = BoundaryCheckReport(
                    ok=False,
                    violations=("unknown_package_kind",),
                    package_kind="personal_backup",
                )
                return False
            report = validate_package_boundary(
                package_kind,
                payload,
                expected_cfg_version=self._expected_cfg_version(manifest, payload),
                asset_ids=self._asset_ids,
            )
        except Exception:  # noqa: BLE001 - boundary verification fails closed
            self.last_report = BoundaryCheckReport(
                ok=False,
                violations=("boundary_verification_error",),
                package_kind="personal_backup",
            )
            return False
        self.last_report = report
        return report.ok

    @staticmethod
    def _resolve_package_kind(
        manifest: BackupManifest, payload: Mapping[str, Any]
    ) -> BackupPackageKind | None:
        if manifest.kind == "default_settings_package":
            return "default_settings_package"
        if manifest.kind not in {"regular", "personal_backup"}:
            return None
        if _text(payload.get("package_kind")) == "default_settings_package":
            return "default_settings_package"
        return "personal_backup"

    @staticmethod
    def _expected_cfg_version(
        manifest: BackupManifest, payload: Mapping[str, Any]
    ) -> str | None:
        has_character_data = bool(
            payload.get("characters")
            or payload.get("memories")
            or payload.get("experiences")
            or payload.get("emotions")
            or payload.get("relationships")
            or payload.get("conversations")
            or payload.get("config_version")
            or payload.get("config_versions")
            or payload.get("transient_media")
        )
        if not has_character_data:
            return None
        return expected_config_version(manifest)
