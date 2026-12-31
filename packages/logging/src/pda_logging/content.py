"""Independent content-capture policy and toggles for PDA logging (LOG-08).

This module is standard-library only and carries no third-party or sibling
``pda_*`` dependencies. It owns the privacy boundary for raw content capture:

* Every content category has its own independent toggle. All toggles default to
  ``False``/``"off"`` and enabling one never enables another.
* Ephemeral conversations are never captured, even when every toggle is on.
* Excluded fields such as system prompts, conversation history, headers,
  credentials, tokens and secrets are always stripped, regardless of which
  toggle is enabled.
* Captured records carry ``content=True`` and are routed exclusively to the
  isolated content sink. They are never copied to operational logs, consoles,
  JSON operational output, audit, or metrics.
* A content-sink failure never falls back to operational logging of the raw
  content. It increments a thread-safe ``dropped_count`` and emits only a safe
  ``logging.content_sink_failed`` operational event with a safe reason code and
  the drop count.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, is_dataclass
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, cast

__all__ = [
    "CONTENT_SINK_FAILED_EVENT",
    "CONTENT_SINK_FAILED_REASON",
    "CONTENT_SINK_UNAVAILABLE_REASON",
    "EXCLUDED_CONTENT_FIELDS",
    "ContentCaptureConfig",
    "ContentCapturePolicy",
    "ContentCategory",
    "ContentSinkProtocol",
]

CONTENT_SINK_FAILED_EVENT = "logging.content_sink_failed"
CONTENT_SINK_FAILED_REASON = "logging_sink_failed"
CONTENT_SINK_UNAVAILABLE_REASON = "logging_content_sink_unavailable"

_DEFAULT_CONTENT_FILE = "./deploy/logs/content.log"
_MAX_SANITIZE_DEPTH = 8
_TOOL_IO_SCOPES: frozenset[str] = frozenset({"off", "args", "result", "both"})

EXCLUDED_CONTENT_FIELDS: frozenset[str] = frozenset(
    {
        "system_prompt",
        "conversation_history",
        "auth_header",
        "authorization",
        "cookie",
        "headers",
        "credentials",
        "token",
        "secret",
        "api_key",
    }
)

# Normalized variants and common sensitive suffixes of the excluded fields.
_EXCLUDED_FIELD_NAMES: frozenset[str] = EXCLUDED_CONTENT_FIELDS | frozenset(
    {
        "auth_headers",
        "cookie",
        "cookies",
        "credential",
        "header",
        "apikey",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "password",
        "passwd",
        "pwd",
        "private_key",
        "access_key",
        "session",
        "session_id",
        "secret_key",
        "secretkey",
        "auth",
        "auth_data",
        "authdata",
        "bearer",
        "jwt",
    }
)

_EXCLUDED_SUFFIXES: tuple[str, ...] = (
    "_token",
    "_secret",
    "_secret_key",
    "_api_key",
    "_password",
    "_cookie",
    "_cookies",
    "_credential",
    "_credentials",
    "_authorization",
    "_header",
    "_headers",
    "_jwt",
    "_bearer",
    "_auth",
    "_auth_data",
)

_EXCLUDED_PREFIXES: tuple[str, ...] = (
    "authorization",
    "auth_header",
    "system_prompt",
    "conversation_history",
    "api_key",
    "apikey",
)

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TYPE_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_]+")
_MAX_TYPE_NAME_LENGTH = 64


class ContentCategory(StrEnum):
    """Independent raw-content capture categories."""

    CHAT_LOGGING = "chat_logging"
    USER_MESSAGE = "user_message"
    ASSISTANT_RESPONSE = "assistant_response"
    TOOL_ARGS = "tool_args"
    TOOL_RESULT = "tool_result"
    RAW_MODEL_JSONC = "raw_model_jsonc"
    STREAM_FRAME = "stream_frame"
    NETWORK_METADATA = "network_metadata"


def _require_bool(name: str, value: object) -> None:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a boolean")


def _normalize_path_field(name: str, value: object) -> str | Path | None:
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        return value
    if isinstance(value, Path):
        return value
    raise TypeError(f"{name} must be a string, Path, or None")


@dataclass(frozen=True, slots=True)
class ContentCaptureConfig:
    """Frozen content-capture toggles; every toggle is independent and off."""

    chat_logging: bool = False
    log_user_messages: bool = False
    log_assistant_responses: bool = False
    log_tool_io: bool = False
    tool_io_scope: Literal["off", "args", "result", "both"] = "off"
    log_raw_model_jsonc: bool = False
    log_stream_frames: bool = False
    log_network_metadata: bool = False
    content_file: str | Path | None = None
    operational_log_file: str | Path | None = None

    def __post_init__(self) -> None:
        _require_bool("chat_logging", self.chat_logging)
        _require_bool("log_user_messages", self.log_user_messages)
        _require_bool("log_assistant_responses", self.log_assistant_responses)
        _require_bool("log_tool_io", self.log_tool_io)
        _require_bool("log_raw_model_jsonc", self.log_raw_model_jsonc)
        _require_bool("log_stream_frames", self.log_stream_frames)
        _require_bool("log_network_metadata", self.log_network_metadata)

        if self.tool_io_scope not in _TOOL_IO_SCOPES:
            raise ValueError(
                "tool_io_scope must be 'off', 'args', 'result', or 'both'"
            )

        object.__setattr__(
            self,
            "content_file",
            _normalize_path_field("content_file", self.content_file),
        )
        object.__setattr__(
            self,
            "operational_log_file",
            _normalize_path_field(
                "operational_log_file",
                self.operational_log_file,
            ),
        )

    def any_enabled(self) -> bool:
        """Return whether any content toggle is enabled.

        ``tool_io_scope`` alone does not count: it has an effect only when
        ``log_tool_io`` is enabled.
        """

        return bool(
            self.chat_logging
            or self.log_user_messages
            or self.log_assistant_responses
            or self.log_tool_io
            or self.log_raw_model_jsonc
            or self.log_stream_frames
            or self.log_network_metadata
        )

    def resolve_content_file(self) -> Path | None:
        """Resolve the isolated content sink path for the current toggles.

        Returns ``None`` when no content toggle is enabled. Otherwise an
        explicit ``content_file`` wins, then ``<operational_log_file>.content``,
        and finally the default ``./deploy/logs/content.log``.
        """

        if not self.any_enabled():
            return None
        if self.content_file is not None:
            return Path(self.content_file)
        if self.operational_log_file is not None:
            return Path(f"{self.operational_log_file}.content")
        return Path(_DEFAULT_CONTENT_FILE)


class ContentSinkProtocol(Protocol):
    """Isolated sink contract for content-capture records."""

    def write_content(self, record: Mapping[str, Any]) -> None:
        """Write one content-capture record."""


class _TraceLike(Protocol):
    def to_dict(self) -> Mapping[str, Any]:
        """Return the trace as a mapping."""


def _normalize_key(key: str) -> str:
    camel_split = _CAMEL_BOUNDARY_RE.sub("_", key)
    return _NON_ALNUM_RE.sub("_", camel_split.lower()).strip("_")


def _is_excluded_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if not normalized:
        return True
    if normalized in _EXCLUDED_FIELD_NAMES:
        return True
    if normalized.startswith(_EXCLUDED_PREFIXES):
        return True
    return normalized.endswith(_EXCLUDED_SUFFIXES)


def _redacted_object_placeholder(value: Any) -> str:
    try:
        raw_name = type(value).__name__
    except Exception:  # noqa: BLE001 - hostile objects must not raise
        raw_name = "object"
    safe_name = (
        _TYPE_NAME_SAFE_RE.sub("_", raw_name).strip("_")[:_MAX_TYPE_NAME_LENGTH]
    )
    return f"<redacted-object:{safe_name or 'object'}>"


def _sanitize_object(value: Any, *, depth: int) -> Any:
    """Convert a non-primitive object into sanitized data or a safe placeholder."""

    if depth > _MAX_SANITIZE_DEPTH:
        return "<truncated:nesting>"
    if is_dataclass(value) and not isinstance(value, type):
        try:
            field_values = {
                field.name: getattr(value, field.name)
                for field in dataclass_fields(value)
            }
        except Exception:  # noqa: BLE001 - hostile objects degrade safely
            return _redacted_object_placeholder(value)
        return _sanitize_mapping(field_values, depth=depth)
    for method_name in ("model_dump", "to_dict"):
        try:
            method = getattr(value, method_name, None)
            if not callable(method):
                continue
            dumped = method()
        except Exception:  # noqa: BLE001 - hostile objects degrade safely
            return _redacted_object_placeholder(value)
        if not isinstance(dumped, Mapping):
            return _redacted_object_placeholder(value)
        return _sanitize_mapping(cast(Mapping[str, Any], dumped), depth=depth)
    return _redacted_object_placeholder(value)


def _sanitize_value(value: Any, *, depth: int) -> Any:
    if depth > _MAX_SANITIZE_DEPTH:
        return "<truncated:nesting>"
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return _sanitize_mapping(cast(Mapping[str, Any], value), depth=depth)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_sanitize_value(item, depth=depth + 1) for item in value]
    return _sanitize_object(value, depth=depth + 1)


def _sanitize_mapping(
    mapping: Mapping[str, Any],
    *,
    depth: int,
) -> dict[str, Any]:
    if depth > _MAX_SANITIZE_DEPTH:
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in mapping.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if _is_excluded_key(key):
            continue
        sanitized[key] = _sanitize_value(value, depth=depth + 1)
    return sanitized


def _resolve_trace(
    trace: Mapping[str, Any] | _TraceLike | None,
) -> dict[str, Any] | None:
    if trace is None:
        return None
    if isinstance(trace, Mapping):
        raw: Mapping[str, Any] = trace
    else:
        to_dict = getattr(trace, "to_dict", None)
        if not callable(to_dict):
            raise TypeError("trace must be a mapping, have to_dict(), or be None")
        converted = to_dict()
        if not isinstance(converted, Mapping):
            raise TypeError("trace.to_dict() must return a mapping")
        raw = cast(Mapping[str, Any], converted)
    return _sanitize_mapping(raw, depth=0)


def _format_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class ContentCapturePolicy:
    """Decide and route raw content capture to the isolated content sink.

    The policy never writes captured content to operational logging. It only
    emits a safe ``logging.content_sink_failed`` event when a content sink
    write fails or no sink is available; that event carries a safe reason code
    and ``dropped_count`` only.
    """

    def __init__(
        self,
        config: ContentCaptureConfig | None = None,
        content_sink: ContentSinkProtocol | None = None,
        *,
        operational_emit: Callable[..., Any] | None = None,
        dedup_max_size: int = 10_000,
    ) -> None:
        if config is None:
            config = ContentCaptureConfig()
        if not isinstance(config, ContentCaptureConfig):
            raise TypeError("config must be a ContentCaptureConfig or None")
        if content_sink is not None and not callable(
            getattr(content_sink, "write_content", None)
        ):
            raise TypeError("content_sink must provide write_content(record)")
        if operational_emit is not None and not callable(operational_emit):
            raise TypeError("operational_emit must be callable or None")
        if (
            isinstance(dedup_max_size, bool)
            or not isinstance(dedup_max_size, int)
            or dedup_max_size < 1
        ):
            raise ValueError("dedup_max_size must be a positive integer")

        self._config = config
        self._content_sink = content_sink
        self._operational_emit = operational_emit
        self._dedup_max_size = dedup_max_size
        self._lock = threading.Lock()
        self._dropped_count = 0
        self._dedup_keys: OrderedDict[str, None] = OrderedDict()

    @property
    def config(self) -> ContentCaptureConfig:
        return self._config

    @property
    def content_sink(self) -> ContentSinkProtocol | None:
        return self._content_sink

    @property
    def dropped_count(self) -> int:
        """Thread-safe count of records dropped after sink failure."""

        with self._lock:
            return self._dropped_count

    def is_allowed(
        self,
        category: ContentCategory,
        *,
        ephemeral: bool = False,
    ) -> bool:
        """Return whether ``category`` may be captured under this policy.

        Ephemeral conversations always return ``False``. Every toggle is
        evaluated independently, and ``tool_io_scope`` applies only while
        ``log_tool_io`` is enabled. ``chat_logging`` preserves the FR-23
        contract regardless of the detailed message toggles.
        """

        if not isinstance(category, ContentCategory):
            raise TypeError("category must be a ContentCategory")
        if ephemeral:
            return False

        if category is ContentCategory.CHAT_LOGGING:
            return self._config.chat_logging
        if category is ContentCategory.USER_MESSAGE:
            return self._config.log_user_messages
        if category is ContentCategory.ASSISTANT_RESPONSE:
            return self._config.log_assistant_responses
        if category is ContentCategory.TOOL_ARGS:
            return self._config.log_tool_io and self._config.tool_io_scope in (
                "args",
                "both",
            )
        if category is ContentCategory.TOOL_RESULT:
            return self._config.log_tool_io and self._config.tool_io_scope in (
                "result",
                "both",
            )
        if category is ContentCategory.RAW_MODEL_JSONC:
            return self._config.log_raw_model_jsonc
        if category is ContentCategory.STREAM_FRAME:
            return self._config.log_stream_frames
        if category is ContentCategory.NETWORK_METADATA:
            return self._config.log_network_metadata
        return False

    def _claim_dedup(self, dedup_key: str) -> bool:
        with self._lock:
            if dedup_key in self._dedup_keys:
                return False
            self._dedup_keys[dedup_key] = None
            while len(self._dedup_keys) > self._dedup_max_size:
                self._dedup_keys.popitem(last=False)
            return True

    def _release_dedup(self, dedup_key: str | None) -> None:
        if dedup_key is None:
            return
        with self._lock:
            self._dedup_keys.pop(dedup_key, None)

    def _emit_sink_failure(self, reason: str, dropped_count: int) -> None:
        fields: dict[str, Any] = {
            "reason": reason,
            "dropped_count": dropped_count,
        }
        emitter = self._operational_emit
        if emitter is None:
            try:
                logging.getLogger("pda_logging.content").warning(
                    "%s reason=%s dropped_count=%d",
                    CONTENT_SINK_FAILED_EVENT,
                    reason,
                    dropped_count,
                )
            except Exception:  # noqa: BLE001 - logging must never propagate
                return
            return
        try:
            emitter(
                "logging",
                CONTENT_SINK_FAILED_EVENT,
                level="warning",
                outcome="failed",
                reason=reason,
                fields=fields,
            )
        except Exception:  # noqa: BLE001 - logging must never propagate
            return

    def _record_drop(self, reason: str) -> None:
        with self._lock:
            self._dropped_count += 1
            dropped_count = self._dropped_count
        self._emit_sink_failure(reason, dropped_count)

    def capture(
        self,
        category: ContentCategory,
        payload: Mapping[str, Any],
        *,
        ephemeral: bool = False,
        trace: Mapping[str, Any] | _TraceLike | None = None,
        dedup_key: str | None = None,
    ) -> bool:
        """Capture ``payload`` to the isolated content sink when allowed.

        Returns ``True`` only when the record was handed to the content sink.
        Denied, ephemeral, duplicate, and failed writes return ``False`` and
        never fall back to operational logging of raw content.
        """

        if not isinstance(category, ContentCategory):
            raise TypeError("category must be a ContentCategory")
        if not isinstance(payload, Mapping):
            raise TypeError("payload must be a mapping")
        if not self.is_allowed(category, ephemeral=ephemeral):
            return False

        claimed_dedup: str | None = None
        if dedup_key is not None:
            claimed_dedup = str(dedup_key)
            if not self._claim_dedup(claimed_dedup):
                return False

        try:
            record = _sanitize_mapping(payload, depth=0)
            record["content"] = True
            record["category"] = category.value
            record["timestamp"] = _format_timestamp()
            resolved_trace = _resolve_trace(trace)
        except Exception:  # noqa: BLE001 - capture must never raise
            self._release_dedup(claimed_dedup)
            self._record_drop(CONTENT_SINK_FAILED_REASON)
            return False

        if resolved_trace is not None:
            record["trace"] = resolved_trace

        sink = self._content_sink
        if sink is None:
            self._release_dedup(claimed_dedup)
            self._record_drop(CONTENT_SINK_UNAVAILABLE_REASON)
            return False
        try:
            sink.write_content(record)
        except Exception:  # noqa: BLE001 - sink failure must not propagate
            self._release_dedup(claimed_dedup)
            self._record_drop(CONTENT_SINK_FAILED_REASON)
            return False
        return True
