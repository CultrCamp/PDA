"""Preflight validation and service for atomic global character activation (CSI-07)."""

from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict, deque
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI

from pda_logging import emit_once
from pda_logging.audit_bridge import LoggingAuditBridge
from pda_logging.logging_audit import (
    AuditCoordinator,
    AuditReceipt,
    AuditRecord,
    AuditStoreProtocol,
    ReceiptStoreProtocol,
)
from pda_persistence.characters import (
    ActiveCharacterState,
    CharacterActivate,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
    activation_request_hash,
)
from pda_persistence.chat import ChatMissing, ChatUnavailable
from pda_persistence.env_config import DEFAULT_LOCALE
from pda_persistence.i18n import translate_server_message
from pda_persistence.providers import ProviderNotFound, ProviderUnavailable
from pda_security.audit_bridge import (
    AuditBridgeResult,
    emit_audit_write_failed,
    normalize_trace_id,
)

logger = logging.getLogger(__name__)

CHARACTER_DOMAIN = "character"
CHARACTER_POLICY_VERSION = "character-policy-v1"

_AUDIT_ACTIONS = frozenset(
    {
        "switch",
        "core_edit",
        "binding_update",
        "package_import",
        "package_export",
    }
)


def safe_character_audit_reason(exc: BaseException) -> str:
    """Return a bounded, non-sensitive reason code for a character failure."""

    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.strip():
        return code.strip()
    if isinstance(exc, CharacterConflict):
        text = str(exc).strip()
        if text:
            return text
    return "operation_failed"


def _normalize_version(name: str, value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a version string, int or None")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    raise TypeError(f"{name} must be a version string, int or None")


def _normalize_generation(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("generation must be a non-negative integer")
    return value


def _normalize_bundle_version(value: object) -> str | None:
    return _normalize_version("bundle_version", value)


def _normalize_changed_fields(
    changed_fields: Sequence[str] | None,
) -> list[str] | None:
    if changed_fields is None:
        return None
    if isinstance(changed_fields, (str, bytes)) or not isinstance(
        changed_fields, Sequence
    ):
        raise TypeError("changed_fields must be a sequence of field names")
    names: list[str] = []
    for field_name in changed_fields:
        if not isinstance(field_name, str):
            raise TypeError("changed_fields entries must be strings")
        stripped = field_name.strip()
        if not stripped:
            raise ValueError("changed_fields entries must be non-empty strings")
        names.append(stripped)
    return names


def character_audit_record(
    *,
    action: str,
    actor_scope: str,
    object_ref: str,
    outcome: str,
    previous_version: str | int | None = None,
    new_version: str | int | None = None,
    generation: int = 0,
    bundle_version: str | int | None = None,
    trace_id: str | UUID | None = None,
    request_id: str | UUID | None = None,
    policy_version: str | None = None,
    reason: str | None = None,
    changed_fields: Sequence[str] | None = None,
    event_id: str | None = None,
) -> AuditRecord:
    """Build a character-domain :class:`AuditRecord`.

    Character audit records carry ``actor_scope``, ``action``, ``object_ref``,
    ``outcome``, trace IDs (``trace_id``/``request_id``), a policy version
    (``policy_version``, defaulting to :data:`CHARACTER_POLICY_VERSION` for
    both success and failure/denial records), an ``event_id`` and the
    version/generation transition (``previous_version``, ``new_version`` for
    bundle/config versions and ``generation`` as a non-negative integer).
    ``changed_fields`` contains field *names* only.

    Secret values, credentials and raw content (system prompts, tone text,
    character card prose) are never accepted as inputs and are never stored.
    """

    if not isinstance(action, str) or not action.strip():
        raise ValueError("action must be a non-empty string")
    if action not in _AUDIT_ACTIONS:
        raise ValueError(f"unsupported character audit action: {action!r}")
    if not isinstance(actor_scope, str) or not actor_scope.strip():
        raise ValueError("actor_scope must be a non-empty string")
    if not isinstance(object_ref, str) or not object_ref.strip():
        raise ValueError("object_ref must be a non-empty string")
    if not isinstance(outcome, str) or not outcome.strip():
        raise ValueError("outcome must be a non-empty string")

    previous = _normalize_version("previous_version", previous_version)
    new = _normalize_version("new_version", new_version)
    generation_value = _normalize_generation(generation)
    bundle_version_value = _normalize_bundle_version(bundle_version)
    field_names = _normalize_changed_fields(changed_fields)

    resolved_policy = (
        policy_version.strip() if isinstance(policy_version, str) else ""
    )
    if not resolved_policy:
        resolved_policy = CHARACTER_POLICY_VERSION

    metadata: dict[str, Any] = {
        "previous_version": previous,
        "new_version": new,
        "generation": generation_value,
    }
    if bundle_version_value is not None:
        metadata["bundle_version"] = bundle_version_value
    if field_names is not None:
        metadata["changed_fields"] = field_names

    return AuditRecord(
        event_id=event_id if event_id is not None else f"{CHARACTER_DOMAIN}-{uuid4()}",
        domain=CHARACTER_DOMAIN,
        action=action.strip(),
        actor_scope=actor_scope.strip(),
        object_ref=object_ref.strip(),
        outcome=outcome.strip(),
        reason=reason,
        trace_id=normalize_trace_id(trace_id),
        request_id=normalize_trace_id(request_id),
        policy_version=resolved_policy,
        metadata=metadata,
    )


class _NoopTransaction:
    """Minimal ``TransactionProtocol`` for a denied audit write."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


def _noop_state_change(tx: _NoopTransaction) -> None:
    del tx


def _require_bounded_maxlen(maxlen: int) -> int:
    if isinstance(maxlen, bool) or not isinstance(maxlen, int) or maxlen < 1:
        raise ValueError("maxlen must be a positive integer")
    return maxlen


class _BoundedAuditStore:
    """Bounded, thread-safe fallback ``AuditStoreProtocol`` implementation.

    The default character audit bridge is process-lifetime and must not grow
    memory without bound, so this fallback keeps at most ``maxlen`` most
    recent committed records and dedup keys in a
    :class:`collections.deque` / :class:`collections.OrderedDict` guarded by a
    lock. It is not durable: durable ``auth_audit`` persistence is handled by
    ``character_store``, and production callers may inject a durable
    ``AuditStoreProtocol`` implementation instead.
    """

    def __init__(self, maxlen: int = 1000) -> None:
        self._maxlen = _require_bounded_maxlen(maxlen)
        self._lock = threading.Lock()
        self._records: deque[AuditRecord] = deque(maxlen=self._maxlen)
        self._ids_by_dedup_key: OrderedDict[str, str] = OrderedDict()

    @property
    def maxlen(self) -> int:
        return self._maxlen

    @property
    def records(self) -> tuple[AuditRecord, ...]:
        """Snapshot of retained committed records in insertion order."""

        with self._lock:
            return tuple(self._records)

    @property
    def dedup_key_count(self) -> int:
        with self._lock:
            return len(self._ids_by_dedup_key)

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        del tx
        with self._lock:
            if dedup_key is not None:
                existing = self._ids_by_dedup_key.get(dedup_key)
                if existing is not None:
                    return existing
            self._records.append(record)
            record_id = record.event_id
            if dedup_key is not None:
                self._ids_by_dedup_key[dedup_key] = record_id
                while len(self._ids_by_dedup_key) > self._maxlen:
                    self._ids_by_dedup_key.popitem(last=False)
            return record_id


class _BoundedReceiptStore:
    """Bounded, thread-safe fallback ``ReceiptStoreProtocol`` implementation.

    Keeps at most ``maxlen`` pending receipts and reconciled dedup keys so the
    default process-lifetime bridge cannot grow without bound. It is not
    durable; production cross-store callers must inject a durable receipt
    store (for example :class:`~pda_logging.logging_audit.JsonlFileReceiptStore`).
    """

    def __init__(self, maxlen: int = 1000) -> None:
        self._maxlen = _require_bounded_maxlen(maxlen)
        self._lock = threading.Lock()
        self._receipts: OrderedDict[str, AuditReceipt] = OrderedDict()
        self._reconciled: OrderedDict[str, None] = OrderedDict()

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def save_receipt(self, receipt: AuditReceipt) -> bool:
        if not isinstance(receipt, AuditReceipt):
            raise TypeError("receipt must be an AuditReceipt")
        with self._lock:
            if (
                receipt.dedup_key in self._reconciled
                or receipt.dedup_key in self._receipts
            ):
                return False
            self._receipts[receipt.dedup_key] = receipt
            while len(self._receipts) > self._maxlen:
                self._receipts.popitem(last=False)
            return True

    def list_pending(self) -> Sequence[AuditReceipt]:
        with self._lock:
            return tuple(
                receipt
                for dedup_key, receipt in self._receipts.items()
                if dedup_key not in self._reconciled
            )

    def mark_reconciled(self, dedup_key: str) -> None:
        if not isinstance(dedup_key, str) or not dedup_key.strip():
            raise ValueError("dedup_key must be a non-empty string")
        with self._lock:
            self._reconciled[dedup_key] = None
            while len(self._reconciled) > self._maxlen:
                self._reconciled.popitem(last=False)

    def is_reconciled(self, dedup_key: str) -> bool:
        if not isinstance(dedup_key, str) or not dedup_key.strip():
            raise ValueError("dedup_key must be a non-empty string")
        with self._lock:
            return dedup_key in self._reconciled


class CharacterAuditBridge:
    """Coordinate character audit writes and bridge committed records.

    Character switching, core personality edit, binding updates and package
    import/export route their audit records through
    :class:`~pda_logging.logging_audit.AuditCoordinator` (operational -> audit)
    and :class:`~pda_logging.audit_bridge.LoggingAuditBridge` (committed audit
    -> operational ``audit.character.<action>`` event).

    Committed records bridge once with ``bridge_depth=1`` and
    ``source="logging_audit_bridge"``. The same ``previous_version``,
    ``new_version`` and integer ``generation`` carried by the audit record are
    attached to the bridged operational event so both identify the same
    transition. On audit storage failure the coordinator emits the safe
    ``audit.write_failed`` event, never relaxes the original outcome/denial
    and never re-executes the domain operation. Bridge-originated events are
    refused by the Layer 3 audit write guard
    (:func:`pda_logging.audit_bridge.should_ignore_for_audit_write`), so they
    cannot create another audit row.

    When no store is injected the bridge uses bounded in-memory fallbacks
    (:class:`_BoundedAuditStore` and :class:`_BoundedReceiptStore`, each
    retaining at most 1000 entries) so default process-lifetime usage never
    grows memory without bound. These fallbacks are not durable: durable
    ``auth_audit`` persistence is handled by ``character_store``, and
    production callers may inject a durable ``AuditStoreProtocol`` /
    ``ReceiptStoreProtocol`` implementation.
    """

    def __init__(
        self,
        audit_store: AuditStoreProtocol | None = None,
        *,
        receipt_store: ReceiptStoreProtocol | None = None,
        logging_bridge: LoggingAuditBridge | None = None,
    ) -> None:
        self._audit_store: AuditStoreProtocol = (
            audit_store if audit_store is not None else _BoundedAuditStore()
        )
        self._receipt_store: ReceiptStoreProtocol = (
            receipt_store
            if receipt_store is not None
            else _BoundedReceiptStore()
        )
        self._coordinator = AuditCoordinator(self._audit_store, self._receipt_store)
        self._lock = threading.Lock()
        self._transitions: dict[str, dict[str, Any]] = {}
        self._logging_bridge = (
            logging_bridge
            if logging_bridge is not None
            else LoggingAuditBridge(emitter=self._emit_with_transition)
        )

    @property
    def logging_bridge(self) -> LoggingAuditBridge:
        return self._logging_bridge

    @property
    def audit_store(self) -> AuditStoreProtocol:
        return self._audit_store

    @property
    def write_failure_count(self) -> int:
        return self._coordinator.write_failure_count

    def should_ignore_for_audit_write(self, event_or_fields: object) -> bool:
        return self._logging_bridge.should_ignore_for_audit_write(event_or_fields)

    def guard_audit_write(self, event_or_fields: object) -> bool:
        return self._logging_bridge.guard_audit_write(event_or_fields)

    def _emit_with_transition(self, **kwargs: Any) -> bool:
        fields = dict(kwargs.pop("fields", {}) or {})
        record_id = fields.get("audit_record_id")
        extra: dict[str, Any] | None = None
        if isinstance(record_id, str):
            with self._lock:
                extra = self._transitions.pop(record_id, None)
        if extra:
            fields.update(extra)
        return emit_once(fields=fields, **kwargs)

    def _remember_transition(self, record: AuditRecord) -> None:
        extra = {
            key: record.metadata[key]
            for key in (
                "previous_version",
                "new_version",
                "generation",
                "bundle_version",
                "changed_fields",
            )
            if key in record.metadata
        }
        with self._lock:
            self._transitions[record.event_id] = extra

    def record_audit_record(
        self,
        record: AuditRecord,
        *,
        dedup_key: str | None = None,
        denied: bool = False,
    ) -> AuditBridgeResult:
        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        if record.domain != CHARACTER_DOMAIN:
            raise ValueError("character bridge requires a character-domain AuditRecord")
        if not isinstance(denied, bool):
            raise TypeError("denied must be a boolean")
        if self._logging_bridge.should_ignore_for_audit_write(record):
            return AuditBridgeResult(record=record, committed=False)
        self._remember_transition(record)
        key = dedup_key if dedup_key is not None else record.event_id
        try:
            if denied:
                committed = self._coordinator.execute_in_transaction(
                    _NoopTransaction,
                    _noop_state_change,
                    record,
                    denied=True,
                )
            else:
                committed = self._coordinator.record_cross_store(
                    record,
                    dedup_key=key,
                )
            if committed:
                self._logging_bridge.emit_committed_audit(record)
        finally:
            with self._lock:
                self._transitions.pop(record.event_id, None)
        return AuditBridgeResult(record=record, committed=committed)

    def record_operation(
        self,
        *,
        action: str,
        actor_scope: str,
        object_ref: str,
        outcome: str,
        previous_version: str | int | None = None,
        new_version: str | int | None = None,
        generation: int = 0,
        bundle_version: str | int | None = None,
        trace_id: str | UUID | None = None,
        request_id: str | UUID | None = None,
        policy_version: str | None = None,
        reason: str | None = None,
        changed_fields: Sequence[str] | None = None,
        event_id: str | None = None,
        denied: bool = False,
    ) -> AuditBridgeResult:
        record = character_audit_record(
            action=action,
            actor_scope=actor_scope,
            object_ref=object_ref,
            outcome=outcome,
            previous_version=previous_version,
            new_version=new_version,
            generation=generation,
            bundle_version=bundle_version,
            trace_id=trace_id,
            request_id=request_id,
            policy_version=policy_version,
            reason=reason,
            changed_fields=changed_fields,
            event_id=event_id,
        )
        return self.record_audit_record(record, denied=denied)

    @staticmethod
    def _actor_scope(actor_scope: str | None, owner_id: UUID | str | None) -> str:
        if actor_scope is not None:
            return actor_scope
        if owner_id is not None:
            return f"owner:{owner_id}"
        raise ValueError("actor_scope or owner_id is required")

    @staticmethod
    def _object_ref(
        object_ref: str | None, character_id: UUID | str | None
    ) -> str:
        if object_ref is not None:
            return object_ref
        if character_id is not None:
            return f"character:{character_id}"
        raise ValueError("object_ref or character_id is required")

    def _record_action(
        self,
        action: str,
        *,
        owner_id: UUID | str | None = None,
        actor_scope: str | None = None,
        character_id: UUID | str | None = None,
        object_ref: str | None = None,
        previous_version: str | int | None = None,
        new_version: str | int | None = None,
        generation: int = 0,
        bundle_version: str | int | None = None,
        outcome: str = "ok",
        reason: str | None = None,
        changed_fields: Sequence[str] | None = None,
        trace_id: str | UUID | None = None,
        request_id: str | UUID | None = None,
        event_id: str | None = None,
        denied: bool = False,
    ) -> AuditBridgeResult:
        return self.record_operation(
            action=action,
            actor_scope=self._actor_scope(actor_scope, owner_id),
            object_ref=self._object_ref(object_ref, character_id),
            outcome=outcome,
            previous_version=previous_version,
            new_version=new_version,
            generation=generation,
            bundle_version=bundle_version,
            trace_id=trace_id,
            request_id=request_id,
            reason=reason,
            changed_fields=changed_fields,
            event_id=event_id,
            denied=denied,
        )

    def record_switch(self, **kwargs: Any) -> AuditBridgeResult:
        return self._record_action("switch", **kwargs)

    def record_core_edit(self, **kwargs: Any) -> AuditBridgeResult:
        return self._record_action("core_edit", **kwargs)

    def record_binding_update(self, **kwargs: Any) -> AuditBridgeResult:
        return self._record_action("binding_update", **kwargs)

    def record_package_import(self, **kwargs: Any) -> AuditBridgeResult:
        return self._record_action("package_import", **kwargs)

    def record_package_export(self, **kwargs: Any) -> AuditBridgeResult:
        return self._record_action("package_export", **kwargs)

MAX_RIG_BYTES = 2 * 1024 * 1024
MAX_PART_BYTES = 16 * 1024 * 1024
MAX_RIG_PARTS = 512
MAX_RIG_PARTS_BYTES = 64 * 1024 * 1024


class CharacterValidationUnavailable(Exception):
    """Required preflight validation dependencies are unavailable (fail closed)."""

    def __init__(
        self,
        code: str = "character_validation_unavailable",
        message: str | None = None,
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        self.code = code
        self.message_key = "character_activation.validation_unavailable"
        self.message = (
            message
            if message is not None
            else translate_server_message(self.message_key, locale)
        )
        super().__init__(code)


def _invalid(
    code: str, message_key: str, locale: str = DEFAULT_LOCALE
) -> CharacterBundleInvalid:
    return CharacterBundleInvalid(code, translate_server_message(message_key, locale))


class CharacterActivationValidator:
    """Validate a target Live2D rig, personality bounds, voice and speech profile."""

    def __init__(
        self,
        models_path: Path | FastAPI | None = None,
        characters: Any = None,
        speech_profiles: Any = None,
        providers_store: Any = None,
        *,
        app: FastAPI | None = None,
    ) -> None:
        if isinstance(models_path, FastAPI):
            app = models_path
            models_path = getattr(app.state, "models_path", None)
        self._app = app
        self._models_path = Path(models_path) if models_path is not None else None
        self._characters = characters
        self._speech_profiles = speech_profiles
        self._providers_store = providers_store

    def _resolve_stores(self) -> None:
        if self._app is None:
            return
        if self._models_path is None:
            value = getattr(self._app.state, "models_path", None)
            if value is not None:
                self._models_path = Path(value)
        if self._characters is None:
            self._characters = getattr(self._app.state, "characters", None)
        if self._speech_profiles is None:
            self._speech_profiles = getattr(self._app.state, "speech_profiles", None)
        if self._providers_store is None:
            self._providers_store = getattr(self._app.state, "providers_store", None)

    async def validate(
        self,
        owner_id: UUID,
        target: CharacterBundle,
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        self._resolve_stores()
        if (
            self._models_path is None
            or not self._models_path.exists()
            or not self._models_path.is_dir()
            or self._models_path.is_symlink()
        ):
            raise CharacterValidationUnavailable(locale=locale)
        if self._speech_profiles is None or self._providers_store is None:
            raise CharacterValidationUnavailable(locale=locale)
        self._validate_personality(target, locale=locale)
        self._validate_live2d(target, locale=locale)
        await self._validate_voice(owner_id, target, locale=locale)
        await self._validate_speech_profile(owner_id, target, locale=locale)

    def _validate_personality(
        self, target: CharacterBundle, *, locale: str = DEFAULT_LOCALE
    ) -> None:
        if target.personality.core_version != 1:
            raise _invalid(
                "character_bundle_invalid",
                "character_activation.core_version_unsupported",
                locale,
            )
        tone = target.personality.tone.strip()
        if not 1 <= len(tone) <= 500:
            raise _invalid(
                "character_bundle_invalid", "character_activation.tone_invalid", locale
            )
        if len(target.personality.system_prompt) > 16000:
            raise _invalid(
                "character_bundle_invalid",
                "character_activation.system_prompt_too_long",
                locale,
            )
        if not 1 <= len(target.name.strip()) <= 128:
            raise _invalid(
                "character_bundle_invalid", "character_activation.name_invalid", locale
            )

    def _safe_child(
        self,
        root: Path,
        relative: PurePosixPath,
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> Path:
        text = relative.as_posix()
        if (
            relative.is_absolute()
            or "\\" in text
            or not relative.parts
            or any(part in ("", ".", "..") for part in relative.parts)
        ):
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_path_invalid",
                locale,
            )
        resolved_root = root.resolve()
        candidate = root.joinpath(*relative.parts)
        try:
            candidate.resolve(strict=False).relative_to(resolved_root)
        except ValueError:
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_path_escape",
                locale,
            ) from None
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_symlink",
                    locale,
                )
        return candidate

    def _validate_live2d(
        self, target: CharacterBundle, *, locale: str = DEFAULT_LOCALE
    ) -> None:
        assert self._models_path is not None
        rig_path = target.live2d.rig_path
        if not rig_path.startswith("/models/"):
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_path_invalid",
                locale,
            )
        relative = PurePosixPath(rig_path[len("/models/") :])
        if len(relative.parts) != 2:
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_path_invalid",
                locale,
            )
        rig_file = self._safe_child(self._models_path, relative, locale=locale)
        pack_dir = rig_file.parent
        try:
            stat = rig_file.stat()
        except OSError:
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_rig_missing",
                locale,
            ) from None
        if not rig_file.is_file() or stat.st_size <= 0 or stat.st_size > MAX_RIG_BYTES:
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_rig_size_invalid",
                locale,
            )
        try:
            rig = json.loads(rig_file.read_text(encoding="utf-8"))
        except OSError, UnicodeError, json.JSONDecodeError:
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_rig_unreadable",
                locale,
            ) from None
        if not isinstance(rig, dict):
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_rig_invalid",
                locale,
            )
        schema = rig.get("schema")
        model_name = rig.get("modelName")
        parts = rig.get("parts")
        if (
            not isinstance(schema, int)
            or isinstance(schema, bool)
            or schema not in (1, 2)
            or not isinstance(model_name, str)
            or not model_name.strip()
            or not isinstance(parts, list)
            or not parts
            or len(parts) > MAX_RIG_PARTS
        ):
            raise _invalid(
                "live2d_asset_unavailable",
                "character_activation.live2d_rig_invalid",
                locale,
            )
        seen_ids: set[str] = set()
        total_bytes = 0
        for part in parts:
            if not isinstance(part, dict):
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_part_invalid",
                    locale,
                )
            part_id = part.get("id")
            src = part.get("src")
            if (
                not isinstance(part_id, str)
                or not part_id.strip()
                or part_id in seen_ids
                or not isinstance(src, str)
                or not src.strip()
            ):
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_part_invalid",
                    locale,
                )
            seen_ids.add(part_id)
            part_file = self._safe_child(pack_dir, PurePosixPath(src), locale=locale)
            try:
                part_stat = part_file.stat()
            except OSError:
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_part_missing",
                    locale,
                ) from None
            if (
                not part_file.is_file()
                or part_stat.st_size <= 0
                or part_stat.st_size > MAX_PART_BYTES
            ):
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_part_size_invalid",
                    locale,
                )
            total_bytes += int(part_stat.st_size)
            if total_bytes > MAX_RIG_PARTS_BYTES:
                raise _invalid(
                    "live2d_asset_unavailable",
                    "character_activation.live2d_bundle_too_large",
                    locale,
                )

    async def _provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        locale: str = DEFAULT_LOCALE,
    ):
        assert self._providers_store is not None
        try:
            return await self._providers_store.get_provider(owner_id, provider_id)
        except ProviderNotFound:
            return None
        except ProviderUnavailable:
            raise CharacterValidationUnavailable(locale=locale) from None
        except Exception:  # noqa: BLE001 - store failures must fail closed.
            raise CharacterValidationUnavailable(locale=locale) from None

    async def _validate_voice(
        self,
        owner_id: UUID,
        target: CharacterBundle,
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        provider_id = target.voice.provider_id
        if provider_id is None:
            if target.voice.voice is not None or target.voice.style is not None:
                raise _invalid(
                    "voice_source_unavailable",
                    "character_activation.voice_provider_unset",
                    locale,
                )
            return
        provider = await self._provider(owner_id, provider_id, locale=locale)
        if (
            provider is None
            or not provider.enabled
            or "tts" not in provider.capabilities
            or not provider.capability_models.get("tts")
        ):
            raise _invalid(
                "voice_source_unavailable",
                "character_activation.tts_provider_unavailable",
                locale,
            )
        voice = target.voice.voice
        if (
            voice is not None
            and provider.capability.voices
            and voice not in provider.capability.voices
        ):
            raise _invalid(
                "voice_source_unavailable",
                "character_activation.voice_unavailable",
                locale,
            )

    async def _validate_speech_profile(
        self,
        owner_id: UUID,
        target: CharacterBundle,
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        assert self._speech_profiles is not None
        try:
            profile = await self._speech_profiles.get(owner_id, target.id)
        except ChatMissing:
            raise _invalid(
                "speech_profile_invalid",
                "character_activation.speech_profile_missing",
                locale,
            ) from None
        except ChatUnavailable:
            raise CharacterValidationUnavailable(locale=locale) from None
        except Exception:  # noqa: BLE001 - store failures must fail closed.
            raise CharacterValidationUnavailable(locale=locale) from None
        if profile.character_id != str(target.id):
            raise _invalid(
                "speech_profile_invalid",
                "character_activation.speech_profile_owner_mismatch",
                locale,
            )
        for binding in profile.fallback_bindings:
            provider_id = binding.provider_id
            if provider_id is None or not binding.model_id:
                raise _invalid(
                    "speech_profile_invalid",
                    "character_activation.fallback_binding_invalid",
                    locale,
                )
            provider = await self._provider(owner_id, provider_id, locale=locale)
            if (
                provider is None
                or not provider.enabled
                or "tts" not in provider.capabilities
                or provider.capability_models.get("tts") != binding.model_id
            ):
                raise _invalid(
                    "speech_profile_invalid",
                    "character_activation.fallback_provider_unavailable",
                    locale,
                )
            if (
                binding.voice is not None
                and provider.capability.voices
                and binding.voice not in provider.capability.voices
            ):
                raise _invalid(
                    "speech_profile_invalid",
                    "character_activation.fallback_voice_unavailable",
                    locale,
                )


class CharacterActivationService:
    """Preflight, atomically activate, then stop previous-generation output."""

    def __init__(
        self,
        app: FastAPI | None = None,
        characters: Any = None,
        validator: Any = None,
        speech_output: Any = None,
        voice_sessions: Any = None,
        audit_bridge: Any = None,
    ) -> None:
        if app is not None and not hasattr(app, "state"):
            if validator is None and characters is None and hasattr(app, "validate"):
                validator = app
                app = None
            elif characters is None:
                characters = app
                app = None
            else:
                app = None
        if (
            characters is not None
            and validator is None
            and hasattr(characters, "validate")
        ):
            validator = characters
            characters = None
        self._app = app
        self._characters = characters
        self._validator = validator
        self._speech_output = speech_output
        self._voice_sessions = voice_sessions
        self._audit_bridge = audit_bridge

    def _character_audit_bridge(self) -> Any:
        if self._audit_bridge is not None:
            return self._audit_bridge
        if self._app is not None:
            configured = getattr(self._app.state, "character_audit_bridge", None)
            if configured is not None:
                self._audit_bridge = configured
                return configured
        bridge = CharacterAuditBridge()
        if self._app is not None:
            try:
                self._app.state.character_audit_bridge = bridge
            except Exception:  # noqa: BLE001 - audit wiring must not break activation.
                self._audit_bridge = bridge
                return bridge
        self._audit_bridge = bridge
        return bridge

    def _record_switch_audit(
        self,
        owner_id: UUID,
        character_id: UUID,
        *,
        previous_version: int | None,
        new_version: int | None,
        generation: int,
        outcome: str,
        bundle_version: str | int | None = None,
        trace_id: UUID | None = None,
        request_id: str | UUID | None = None,
        reason: str | None = None,
        denied: bool = False,
    ) -> None:
        try:
            self._character_audit_bridge().record_switch(
                actor_scope=f"owner:{owner_id}",
                character_id=character_id,
                previous_version=previous_version,
                new_version=new_version,
                generation=generation,
                bundle_version=bundle_version,
                outcome=outcome,
                reason=reason,
                trace_id=normalize_trace_id(trace_id),
                request_id=normalize_trace_id(request_id),
                denied=denied,
            )
        except Exception:  # noqa: BLE001 - audit failure must not change activation.
            emit_audit_write_failed(
                domain=CHARACTER_DOMAIN,
                action="switch",
                denied=denied,
            )

    def _characters_store(self) -> Any:
        store = self._characters
        if store is None and self._app is not None:
            store = getattr(self._app.state, "characters", None)
        if store is None:
            raise ChatUnavailable
        return store

    def _validation(
        self, locale: str = DEFAULT_LOCALE
    ) -> CharacterActivationValidator:
        if self._validator is not None:
            return self._validator
        if self._app is None:
            raise CharacterValidationUnavailable(locale=locale)
        configured = getattr(self._app.state, "character_activation_validator", None)
        if configured is not None and hasattr(configured, "validate"):
            return configured
        models_path = getattr(self._app.state, "models_path", None)
        speech_profiles = getattr(self._app.state, "speech_profiles", None)
        providers_store = getattr(self._app.state, "providers_store", None)
        if models_path is None or speech_profiles is None or providers_store is None:
            raise CharacterValidationUnavailable(locale=locale)
        return CharacterActivationValidator(
            models_path=models_path,
            characters=getattr(self._app.state, "characters", None),
            speech_profiles=speech_profiles,
            providers_store=providers_store,
        )

    async def activate(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: CharacterActivate,
        *,
        idempotency_key: UUID,
        trace_id: UUID | None = None,
        request_id: str | UUID | None = None,
        locale: str = DEFAULT_LOCALE,
    ) -> ActiveCharacterState:
        characters = self._characters_store()
        request_hash = activation_request_hash(character_id, body)
        replay = await characters.replay_activation(
            owner_id, idempotency_key, request_hash
        )
        if replay is not None:
            return replay
        current: ActiveCharacterState | None = None
        try:
            current = await characters.active_state(owner_id)
        except CharacterConflict as exc:
            if str(exc) != "character_mapping_required":
                self._record_switch_audit(
                    owner_id,
                    character_id,
                    previous_version=None,
                    new_version=None,
                    generation=0,
                    outcome="denied",
                    trace_id=trace_id,
                    request_id=request_id,
                    reason=safe_character_audit_reason(exc),
                    denied=True,
                )
                raise
            # Legacy unmapped owners have no active_character row yet; the
            # first activation binds it from version/epoch 1.
            if body.expected_version != 1 or body.expected_epoch != 1:
                self._record_switch_audit(
                    owner_id,
                    character_id,
                    previous_version=None,
                    new_version=None,
                    generation=0,
                    outcome="denied",
                    trace_id=trace_id,
                    request_id=request_id,
                    reason="active_character_conflict",
                    denied=True,
                )
                raise CharacterConflict("active_character_conflict") from None
            current_generation: UUID | None = None
        else:
            if (
                current.active.version != body.expected_version
                or current.active.epoch != body.expected_epoch
            ):
                self._record_switch_audit(
                    owner_id,
                    character_id,
                    previous_version=current.active.version,
                    new_version=None,
                    generation=current.active.epoch,
                    outcome="denied",
                    trace_id=trace_id,
                    request_id=request_id,
                    reason="active_character_conflict",
                    denied=True,
                )
                raise CharacterConflict("active_character_conflict")
            current_generation = current.active.generation_id
        previous_version = None if current is None else current.active.version
        previous_generation = None if current is None else current.active.epoch
        target_bundle_version: int | None = None
        try:
            target = await characters.get(owner_id, character_id)
            target_bundle_version = target.version
            if (
                body.expected_bundle_version is not None
                and target.version != body.expected_bundle_version
            ):
                raise CharacterConflict("character_version_conflict")
            validator = self._validation(locale)
            if isinstance(validator, CharacterActivationValidator):
                await validator.validate(owner_id, target, locale=locale)
            else:
                await validator.validate(owner_id, target)
        except Exception as exc:
            self._record_switch_failure(
                owner_id,
                character_id,
                previous_version=previous_version,
                generation=previous_generation or 0,
                bundle_version=target_bundle_version,
                exc=exc,
                trace_id=trace_id,
                request_id=request_id,
            )
            raise
        try:
            state = await characters.activate(
                owner_id,
                character_id,
                body,
                idempotency_key=idempotency_key,
                trace_id=trace_id,
                prevalidated_bundle_version=target.version,
            )
        except Exception as exc:
            self._record_switch_failure(
                owner_id,
                character_id,
                previous_version=previous_version,
                generation=previous_generation or 0,
                bundle_version=target_bundle_version,
                exc=exc,
                trace_id=trace_id,
                request_id=request_id,
            )
            raise
        self._record_switch_audit(
            owner_id,
            character_id,
            previous_version=previous_version,
            new_version=state.active.version,
            generation=state.active.epoch,
            bundle_version=state.active.bundle_version,
            outcome="ok",
            trace_id=trace_id,
            request_id=request_id,
        )
        if state.active.generation_id != current_generation:
            await self._stop_previous(owner_id)
        return state

    def _record_switch_failure(
        self,
        owner_id: UUID,
        character_id: UUID,
        *,
        previous_version: int | None,
        generation: int,
        exc: BaseException,
        trace_id: UUID | None,
        request_id: str | UUID | None,
        bundle_version: str | int | None = None,
    ) -> None:
        denied = isinstance(exc, (CharacterConflict, CharacterBundleInvalid))
        self._record_switch_audit(
            owner_id,
            character_id,
            previous_version=previous_version,
            new_version=None,
            generation=generation,
            bundle_version=bundle_version,
            outcome="denied" if denied else "failed",
            trace_id=trace_id,
            request_id=request_id,
            reason=safe_character_audit_reason(exc),
            denied=denied,
        )

    async def _stop_previous(self, owner_id: UUID) -> None:
        speech_output = self._speech_output
        if speech_output is None and self._app is not None:
            speech_output = getattr(self._app.state, "speech_output", None)
        if speech_output is not None and hasattr(speech_output, "stop_owner"):
            try:
                await speech_output.stop_owner(owner_id, "character_switched")
            except Exception:  # noqa: BLE001 - activation already committed.
                logger.warning(
                    "character_switch_speech_stop_failed owner_id=%s", owner_id
                )
        voice_sessions = self._voice_sessions
        if voice_sessions is None and self._app is not None:
            voice_sessions = getattr(self._app.state, "voice_sessions", None)
        if voice_sessions is not None and hasattr(voice_sessions, "stop_owner"):
            try:
                await voice_sessions.stop_owner(owner_id)
            except Exception:  # noqa: BLE001 - activation already committed.
                logger.warning(
                    "character_switch_voice_stop_failed owner_id=%s", owner_id
                )
        if self._app is not None:
            from pda_api.voice_providers import invalidate_speech_providers

            invalidate_speech_providers(self._app)
