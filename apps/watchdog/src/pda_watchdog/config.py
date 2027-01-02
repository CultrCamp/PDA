"""YAML configuration for the standalone external watchdog."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from pda_watchdog.protocol import INSTANCE_ID_PATTERN, require_https_url


class WatchdogConfigError(ValueError):
    """Raised when the watchdog configuration cannot be loaded or validated."""


class EmitterConfig(BaseModel):
    """Assistant-side heartbeat emitter configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    heartbeat_url: str
    instance_id: str = Field(pattern=INSTANCE_ID_PATTERN)
    heartbeat_secret_ref: Path
    sequence_file: Path
    interval_seconds: float = Field(default=60.0, gt=0)
    timeout_seconds: float = Field(default=10.0, gt=0)

    @field_validator("heartbeat_url")
    @classmethod
    def _validate_heartbeat_url(cls, value: str) -> str:
        return require_https_url(value)


class WatchdogConfig(BaseModel):
    """Receiver, detector, and independent alert configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    instance_id: str = Field(pattern=INSTANCE_ID_PATTERN)
    expected_interval_seconds: float = Field(gt=0)
    miss_threshold: int = Field(ge=1)
    timestamp_window_seconds: float = Field(default=120.0, gt=0)
    nonce_ttl_seconds: float = Field(default=300.0, gt=0)
    heartbeat_secret_ref: Path
    alert_secret_ref: Path
    alert_webhook_url: str
    state_file: Path
    listen_host: str = Field(default="127.0.0.1", min_length=1)
    listen_port: int = Field(default=9445, ge=1, le=65535)
    trust_proxy_tls_header: bool = False
    tls_certfile: Path | None = None
    tls_keyfile: Path | None = None
    alert_timeout_seconds: float = Field(default=10.0, gt=0)
    alert_max_retries: int = Field(default=3, ge=0, le=10)
    alert_retry_backoff_seconds: float = Field(default=0.5, ge=0)
    emitter: EmitterConfig | None = None

    @field_validator("alert_webhook_url")
    @classmethod
    def _validate_alert_webhook_url(cls, value: str) -> str:
        return require_https_url(value)

    @model_validator(mode="after")
    def _validate_tls_and_secrets(self) -> WatchdogConfig:
        if (self.tls_certfile is None) != (self.tls_keyfile is None):
            raise ValueError("tls_certfile and tls_keyfile must be set together")
        if self.heartbeat_secret_ref == self.alert_secret_ref:
            raise ValueError(
                "heartbeat_secret_ref and alert_secret_ref must be distinct"
            )
        return self


def validate_serving_tls(config: WatchdogConfig) -> None:
    """Require TLS termination in-process or via a trusted proxy header."""
    if config.trust_proxy_tls_header:
        return
    if config.tls_certfile is not None and config.tls_keyfile is not None:
        return
    raise WatchdogConfigError(
        "watchdog requires tls_certfile/tls_keyfile or trust_proxy_tls_header"
    )


def load_config(path: Path) -> WatchdogConfig:
    """Load and validate YAML, resolving relative paths against the config file."""
    config_path = Path(path)
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError:
        raise WatchdogConfigError("watchdog configuration could not be read") from None
    except yaml.YAMLError:
        raise WatchdogConfigError("watchdog configuration is not valid YAML") from None
    if not isinstance(raw, dict):
        raise WatchdogConfigError("watchdog configuration must be a mapping")
    try:
        config = WatchdogConfig.model_validate(raw)
    except ValidationError:
        raise WatchdogConfigError("watchdog configuration is invalid") from None

    base_dir = config_path.parent
    emitter = config.emitter
    if emitter is not None:
        emitter = emitter.model_copy(
            update={
                "heartbeat_secret_ref": _resolve_path(
                    base_dir, emitter.heartbeat_secret_ref
                ),
                "sequence_file": _resolve_path(base_dir, emitter.sequence_file),
            }
        )
    resolved = config.model_copy(
        update={
            "heartbeat_secret_ref": _resolve_path(
                base_dir, config.heartbeat_secret_ref
            ),
            "alert_secret_ref": _resolve_path(base_dir, config.alert_secret_ref),
            "state_file": _resolve_path(base_dir, config.state_file),
            "tls_certfile": (
                None
                if config.tls_certfile is None
                else _resolve_path(base_dir, config.tls_certfile)
            ),
            "tls_keyfile": (
                None
                if config.tls_keyfile is None
                else _resolve_path(base_dir, config.tls_keyfile)
            ),
            "emitter": emitter,
        }
    )
    if resolved.heartbeat_secret_ref == resolved.alert_secret_ref:
        raise WatchdogConfigError(
            "heartbeat_secret_ref and alert_secret_ref must be distinct"
        )
    return resolved


def _resolve_path(base_dir: Path, value: Path) -> Path:
    if value.is_absolute():
        return value
    return base_dir / value


__all__ = [
    "EmitterConfig",
    "WatchdogConfig",
    "WatchdogConfigError",
    "load_config",
    "validate_serving_tls",
]
