"""Install configuration YAML: schema, validation, and atomic storage (ADR-026)."""

from __future__ import annotations

import errno
import logging
import os
import tempfile
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    StringConstraints,
    ValidationError,
    model_validator,
)

from pda_file_storage.config import FileStorageConfig, default_file_storage_config
from pda_persistence.env_config import ServerEnvConfig, ServerLoggingConfig
from pda_persistence.providers import (
    DecisionProviderOptions,
    ProviderAdapterType,
    ProviderCapability,
    ProviderCapabilitySettings,
    ProviderQueueSettings,
    ProviderSpeechOptions,
    UsagePolicyConfig,
    is_decision_adapter_type,
    normalize_capabilities,
)

logger = logging.getLogger(__name__)

INSTALL_SCHEMA_VERSION = 1
CONFIG_FILE_ENV = "PDA_CONFIG_FILE"
DEFAULT_CONFIG_PATH = Path("deploy/config.yaml")
_DEFAULT_CAPABILITIES: list[ProviderCapability] = ["llm"]
_LOCK_TIMEOUT_SECONDS = 5.0
_LOCK_RETRY_SECONDS = 0.01


class InstallConfigError(ValueError):
    """Identifiable install configuration failure without secret values."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        fields: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = fields or []


class InstallProviderConfig(BaseModel):
    """One provider source entry in the install YAML (secrets are plaintext)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    provider_key: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[a-zA-Z0-9._-]+$",
        ),
    ]
    adapter_type: ProviderAdapterType = "openai_compatible"
    endpoint: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
    ]
    capabilities: Annotated[
        list[ProviderCapability], Field(min_length=1, max_length=5)
    ] = Field(default_factory=lambda: list(_DEFAULT_CAPABILITIES))
    capability_models: dict[
        ProviderCapability,
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)],
    ] = Field(default_factory=dict)
    capability_settings: ProviderCapabilitySettings = Field(
        default_factory=ProviderCapabilitySettings
    )
    api_key: Annotated[str, Field(max_length=1024)] | None = None
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat = 60.0
    is_default: bool = False
    enabled: bool = True
    allow_fallback: bool = False
    fallback_order: Annotated[int, Field(ge=0, le=100)] = 0
    speech_options: ProviderSpeechOptions = Field(default_factory=ProviderSpeechOptions)
    queue: ProviderQueueSettings = Field(default_factory=ProviderQueueSettings)
    usage_policy: UsagePolicyConfig = Field(default_factory=UsagePolicyConfig)
    decision_options: DecisionProviderOptions | None = None

    @model_validator(mode="after")
    def _validate_decision_fields(self) -> InstallProviderConfig:
        normalized = normalize_capabilities(self.capabilities)
        object.__setattr__(self, "capabilities", normalized)
        is_decision = is_decision_adapter_type(self.adapter_type)
        if is_decision:
            if normalized != ["decision"]:
                raise ValueError(
                    "decision provider requires only the decision capability"
                )
        elif "decision" in normalized:
            raise ValueError(
                "decision capability requires a decision provider adapter type"
            )
        if not is_decision and self.decision_options is not None:
            raise ValueError("decision_options are only valid for decision providers")
        return self


class InstallConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = INSTALL_SCHEMA_VERSION
    server: ServerEnvConfig
    providers: tuple[InstallProviderConfig, ...] = ()
    file_storage: FileStorageConfig = Field(default_factory=default_file_storage_config)


_SAFE_VALIDATION_MESSAGES: dict[str, str] = {
    "extra_forbidden": "Extra inputs are not permitted",
    "literal_error": "Input should be one of the allowed values",
    "union_tag_invalid": "Input tag does not match any of the expected tags",
}
_MIN_REDACTABLE_INPUT_LENGTH = 4


def _sanitized_validation_message(item: Mapping[str, object]) -> str:
    """Return a validation message that never echoes secret input values."""
    error_type = str(item.get("type", ""))
    safe = _SAFE_VALIDATION_MESSAGES.get(error_type)
    if safe is not None:
        return safe
    message = str(item.get("msg", "invalid"))
    raw_input = item.get("input")
    if (
        isinstance(raw_input, str)
        and len(raw_input) >= _MIN_REDACTABLE_INPUT_LENGTH
        and raw_input in message
    ):
        message = message.replace(raw_input, "***")
    return message


def _validation_fields(exc: ValidationError) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for item in exc.errors():
        location = ".".join(str(part) for part in item.get("loc", ()))
        fields.append(
            {
                "field": location,
                "message": _sanitized_validation_message(item),
            }
        )
    return fields


def parse_yaml_mapping(text: str) -> dict[str, object] | None:
    """Parse YAML text into a top-level mapping; return ``None`` when invalid."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def dump_yaml_mapping(data: Mapping[str, object]) -> str:
    """Serialize a mapping as install YAML, raising ``InstallConfigError``."""
    try:
        return yaml.safe_dump(
            data,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
    except yaml.YAMLError:
        raise InstallConfigError(
            "invalid_config", "설정 파일 검증에 실패했습니다."
        ) from None


def render_install_yaml(config: InstallConfig) -> str:
    data = config.model_dump(mode="json", exclude_none=True)
    server = data.get("server")
    if isinstance(server, dict) and server.get("logging") is not None:
        # Nested logging supersedes legacy top-level keys (§6/§7 precedence);
        # keeping default-valued legacy keys would force a boot backfill rewrite.
        for legacy_key in _LEGACY_LOGGING_SERVER_KEYS:
            server.pop(legacy_key, None)
    return yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


_LEGACY_SERVER_KEYS = frozenset({"mcp_http_allowlist"})
_LEGACY_LOGGING_SERVER_KEYS: dict[str, str] = {
    "chat_logging": "chat_logging",
    "log_file": "file",
    "log_max_bytes": "max_bytes",
    "log_backup_count": "backup_count",
}


def _legacy_logging_value(legacy_key: str, value: object) -> object:
    if legacy_key == "log_file" and isinstance(value, str) and not value.strip():
        return None
    return value


def normalize_server_logging_mapping(
    raw_server: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a pure §6-normalized copy of a ``server`` mapping (no file IO)."""
    server: dict[str, Any] = dict(raw_server)
    raw_logging = raw_server.get("logging")
    if raw_logging is None:
        logging_mapping: dict[str, Any] = {}
    elif isinstance(raw_logging, Mapping):
        logging_mapping = dict(raw_logging)
    else:
        raise ValueError("server.logging must be a mapping")

    for legacy_key, new_key in _LEGACY_LOGGING_SERVER_KEYS.items():
        if legacy_key not in raw_server:
            continue
        if new_key not in logging_mapping:
            logging_mapping[new_key] = _legacy_logging_value(
                legacy_key, raw_server[legacy_key]
            )

    for legacy_key in _LEGACY_LOGGING_SERVER_KEYS:
        server.pop(legacy_key, None)

    if raw_server.get("debug") is True and "level" not in logging_mapping:
        logging_mapping["level"] = "debug"

    validated = ServerLoggingConfig.model_validate(logging_mapping)
    server["logging"] = validated.model_dump(mode="json")
    return server


def normalize_install_config_mapping(
    raw_data: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a copy with ``server`` logging normalized; other sections intact."""
    normalized: dict[str, Any] = dict(raw_data)
    server = raw_data.get("server")
    if isinstance(server, Mapping):
        normalized["server"] = normalize_server_logging_mapping(server)
    return normalized


def _validated_normalized_install_config(
    raw_data: Mapping[str, Any],
) -> InstallConfig:
    try:
        normalized = normalize_install_config_mapping(raw_data)
    except ValidationError as exc:
        raise InstallConfigError(
            "invalid_config",
            "설정 값이 올바르지 않습니다.",
            fields=_validation_fields(exc),
        ) from None
    except ValueError as exc:
        raise InstallConfigError(
            "invalid_config",
            "설정 값이 올바르지 않습니다.",
            fields=[{"field": "server.logging", "message": str(exc)}],
        ) from None
    try:
        return InstallConfig.model_validate(_without_legacy_server_keys(normalized))
    except ValidationError as exc:
        raise InstallConfigError(
            "invalid_config",
            "설정 값이 올바르지 않습니다.",
            fields=_validation_fields(exc),
        ) from None


def render_normalized_install_yaml(raw_data: Mapping[str, Any]) -> str:
    """Normalize, validate, and render install YAML with nested ``server.logging``.

    Legacy top-level logging keys are migrated into ``server.logging`` and
    removed from the rendered ``server`` mapping before ``InstallConfig``
    validation. The returned YAML is validated against the same ``extra="forbid"``
    schema as the install loader.

    PyYAML does not preserve YAML comments or some formatting; re-saving through
    this helper can drop comments. This is the accepted tradeoff for using only
    PyYAML instead of adding a third-party YAML dependency (spec §7).
    """
    config = _validated_normalized_install_config(raw_data)
    data = config.model_dump(mode="json")
    server = data.get("server")
    if isinstance(server, dict):
        for legacy_key in _LEGACY_LOGGING_SERVER_KEYS:
            server.pop(legacy_key, None)
    return yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def parse_normalized_install_yaml(yaml_text: str) -> InstallConfig:
    """Parse and validate normalized install YAML with nested ``server.logging``.

    Malformed YAML and non-mapping roots are rejected with ``config_corrupt``;
    invalid types and unknown ``server.logging`` keys are rejected through
    ``InstallConfig`` validation with ``extra="forbid"``.

    PyYAML cannot preserve YAML comments when parsing and re-rendering; callers
    that write the normalized result may lose comments. This is the accepted
    tradeoff of using only PyYAML (spec §7).
    """
    try:
        raw = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        raise InstallConfigError(
            "config_corrupt", "설정 파일 형식이 올바르지 않습니다."
        ) from None
    if not isinstance(raw, Mapping):
        raise InstallConfigError(
            "config_corrupt", "설정 파일 형식이 올바르지 않습니다."
        )
    return _validated_normalized_install_config(raw)


def _without_legacy_server_keys(raw: dict[str, object]) -> dict[str, object]:
    """Drop removed server keys so existing install YAML keeps loading (ADR-039)."""
    server = raw.get("server")
    if not isinstance(server, dict):
        return raw
    if not any(key in server for key in _LEGACY_SERVER_KEYS):
        return raw
    cleaned = {
        key: value for key, value in server.items() if key not in _LEGACY_SERVER_KEYS
    }
    return {**raw, "server": cleaned}


def _read_install_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise InstallConfigError(
            "config_missing", "설정 파일을 찾을 수 없습니다."
        ) from None
    except OSError:
        raise InstallConfigError(
            "config_unreadable", "설정 파일을 읽을 수 없습니다."
        ) from None
    return _parse_install_yaml_mapping(text)


def _parse_install_yaml_mapping(text: str) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        raise InstallConfigError(
            "config_corrupt", "설정 파일 형식이 올바르지 않습니다."
        ) from None
    if not isinstance(raw, dict):
        raise InstallConfigError(
            "config_corrupt", "설정 파일 형식이 올바르지 않습니다."
        ) from None
    if "schema_version" not in raw:
        raise InstallConfigError(
            "invalid_config",
            "설정 값이 올바르지 않습니다.",
            fields=[{"field": "schema_version", "message": "Field required"}],
        )
    version = raw["schema_version"]
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version != INSTALL_SCHEMA_VERSION
    ):
        raise InstallConfigError(
            "unsupported_schema_version",
            "지원하지 않는 설정 스키마 버전입니다.",
            fields=[
                {
                    "field": "schema_version",
                    "message": "unsupported schema version",
                }
            ],
        )
    return raw


def load_install_config(path: Path) -> InstallConfig:
    raw = _read_install_yaml_mapping(path)
    try:
        return InstallConfig.model_validate(_without_legacy_server_keys(raw))
    except ValidationError as exc:
        raise InstallConfigError(
            "invalid_config",
            "설정 값이 올바르지 않습니다.",
            fields=_validation_fields(exc),
        ) from None


class _BackfillSkipped(Exception):
    """Safe internal signal that boot backfill could not write the YAML."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_backfill_reason(exc: OSError, *, default: str) -> str:
    if exc.errno == errno.EROFS:
        return "read_only_fs"
    if isinstance(exc, PermissionError) or exc.errno in (
        errno.EACCES,
        errno.EPERM,
    ):
        return "permission_denied"
    return default


def _is_lock_contention(exc: OSError) -> bool:
    return exc.errno in (
        errno.EACCES,
        errno.EAGAIN,
        errno.EWOULDBLOCK,
        errno.EDEADLK,
    )


def _try_lock_descriptor(descriptor: int) -> None:
    if os.name == "nt":
        import msvcrt

        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"\0")
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_descriptor_lock(descriptor: int) -> None:
    if os.name == "nt":
        import msvcrt

        with suppress(OSError):
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    with suppress(OSError):
        fcntl.flock(descriptor, fcntl.LOCK_UN)


def _acquire_descriptor_lock(descriptor: int) -> None:
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
    while True:
        try:
            _try_lock_descriptor(descriptor)
            return
        except OSError as exc:
            if not _is_lock_contention(exc):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError("lock_timeout") from None
            time.sleep(_LOCK_RETRY_SECONDS)


@contextmanager
def _advisory_lock(lock_path: Path) -> Generator[None]:
    try:
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise _BackfillSkipped(
            _safe_backfill_reason(exc, default="lock_failed")
        ) from None
    try:
        try:
            _acquire_descriptor_lock(descriptor)
        except OSError as exc:
            raise _BackfillSkipped(
                _safe_backfill_reason(exc, default="lock_failed")
            ) from None
        try:
            yield
        finally:
            _release_descriptor_lock(descriptor)
    finally:
        os.close(descriptor)


def _install_config_needs_backfill(
    raw: Mapping[str, Any], config: InstallConfig
) -> bool:
    server = raw.get("server")
    if not isinstance(server, Mapping):
        return False
    if any(key in server for key in _LEGACY_LOGGING_SERVER_KEYS):
        return True
    raw_logging = server.get("logging")
    normalized_logging = (
        config.server.logging.model_dump(mode="json", exclude_none=True)
        if config.server.logging is not None
        else None
    )
    if isinstance(raw_logging, Mapping):
        raw_logging = {
            key: value for key, value in raw_logging.items() if value is not None
        }
    return raw_logging != normalized_logging


def _log_backfill_skipped(reason: str, path: Path) -> None:
    logger.warning(
        "logging_config_backfill_skipped reason=%s filename=%s",
        reason,
        path.name,
    )


def _backfill_install_config(path: Path, initial: InstallConfig) -> InstallConfig:
    lock_path = path.with_name(f"{path.name}.lock")
    try:
        with _advisory_lock(lock_path):
            raw = _read_install_yaml_mapping(path)
            config = _validated_normalized_install_config(raw)
            if not _install_config_needs_backfill(raw, config):
                return config
            payload = render_normalized_install_yaml(raw)
            try:
                _atomic_replace_text(path, payload)
            except OSError as exc:
                _log_backfill_skipped(
                    _safe_backfill_reason(exc, default="write_failed"), path
                )
            return config
    except _BackfillSkipped as exc:
        _log_backfill_skipped(exc.reason, path)
        return initial


def load_install_config_for_boot(path: Path) -> InstallConfig:
    """Load install YAML for server/worker boot, backfilling logging defaults once.

    Missing files, corrupt YAML, and invalid configs raise the same
    ``InstallConfigError`` codes as :func:`load_install_config`. When a write is
    needed, the YAML is re-read under an advisory sibling lock, normalized, and
    atomically replaced with ``0600`` permissions. Lock or write failures never
    fail boot: the normalized in-memory config is returned and a safe
    ``logging_config_backfill_skipped`` warning is logged.
    """
    raw = _read_install_yaml_mapping(path)
    config = _validated_normalized_install_config(raw)
    if not _install_config_needs_backfill(raw, config):
        return config
    return _backfill_install_config(path, config)


def write_install_config(path: Path, config: InstallConfig) -> None:
    """Validate and atomically replace the install YAML with owner-only permissions."""
    payload = render_install_yaml(config)
    try:
        reloaded = InstallConfig.model_validate(yaml.safe_load(payload))
    except yaml.YAMLError, ValidationError:
        raise InstallConfigError(
            "invalid_config", "설정 파일 검증에 실패했습니다."
        ) from None
    if reloaded != config:
        raise InstallConfigError("invalid_config", "설정 파일 검증에 실패했습니다.")

    _atomic_replace_text(path, payload)


def _atomic_replace_text(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_permissions(temporary)
        os.replace(temporary, path)
        _restrict_permissions(path)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def _restrict_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def specified_config_path(explicit: Path | None = None) -> Path | None:
    if explicit is not None:
        return explicit
    configured = os.environ.get(CONFIG_FILE_ENV, "").strip()
    return Path(configured) if configured else None


def resolve_config_path(explicit: Path | None = None) -> Path:
    return specified_config_path(explicit) or DEFAULT_CONFIG_PATH
