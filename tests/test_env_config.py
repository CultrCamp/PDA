"""Unit tests for ``pda_persistence.env_config`` logging configuration (LOG-11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from pda_persistence.env_config import (
    DEFAULT_LOG_BACKUP_COUNT,
    DEFAULT_LOG_MAX_BYTES,
    DEFAULT_LOG_MAX_FIELD_LENGTH,
    DEFAULT_LOG_MAX_LINE_BYTES,
    KNOWN_COMPONENT_LOGGERS,
    KNOWN_THIRD_PARTY_LOGGERS,
    ServerEnvConfig,
    ServerLoggingConfig,
)
from pda_persistence.install_config import InstallConfig, render_install_yaml

_SERVER_BASE: dict[str, Any] = {
    "postgres_host": "db.example.test",
    "postgres_database": "pda",
    "postgres_username": "owner",
}

_CONTENT_TOGGLE_FIELDS = (
    "chat_logging",
    "log_user_messages",
    "log_assistant_responses",
    "log_tool_io",
    "log_raw_model_jsonc",
    "log_stream_frames",
    "log_network_metadata",
)


def _logging(**overrides: Any) -> ServerLoggingConfig:
    return ServerLoggingConfig.model_validate(overrides)


def _server(**overrides: Any) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate({**_SERVER_BASE, **overrides})


def test_logging_config_defaults() -> None:
    cfg = ServerLoggingConfig()

    assert cfg.level == "info"
    assert cfg.component_levels == {}
    assert cfg.third_party_levels == {}
    assert cfg.format == "console"
    assert cfg.timestamp_format == "iso8601"
    assert cfg.timezone is None
    assert cfg.file is None
    assert cfg.max_bytes == DEFAULT_LOG_MAX_BYTES == 10_485_760
    assert cfg.backup_count == DEFAULT_LOG_BACKUP_COUNT == 5
    assert cfg.retention_days is None
    assert cfg.max_field_length == DEFAULT_LOG_MAX_FIELD_LENGTH == 2048
    assert cfg.max_line_bytes == DEFAULT_LOG_MAX_LINE_BYTES == 16_384
    assert cfg.sampling == "off"
    assert cfg.chat_logging is False
    assert cfg.log_user_messages is False
    assert cfg.log_assistant_responses is False
    assert cfg.log_tool_io is False
    assert cfg.tool_io_scope == "off"
    assert cfg.log_raw_model_jsonc is False
    assert cfg.log_stream_frames is False
    assert cfg.log_network_metadata is False
    assert cfg.content_file is None


def test_logging_config_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        _logging(unknown_key=True)
    with pytest.raises(ValidationError):
        _server(logging={"unknown_key": True})


def test_logging_config_is_frozen() -> None:
    cfg = ServerLoggingConfig()

    attribute = "level"
    with pytest.raises(ValidationError):
        setattr(cfg, attribute, "debug")


@pytest.mark.parametrize(
    "value",
    ["trace", "debug", "info", "warning", "error", "DEBUG", "Info", " warning "],
)
def test_logging_level_accepts_and_normalizes_case(value: str) -> None:
    assert _logging(level=value).level == value.strip().lower()


@pytest.mark.parametrize(
    "value",
    ["", "critical", "warn", "fatal", "verbose", 1, True, None],
)
def test_logging_level_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValidationError):
        _logging(level=value)


@pytest.mark.parametrize("name", sorted(KNOWN_COMPONENT_LOGGERS))
def test_component_levels_accepts_known_loggers(name: str) -> None:
    configured = _logging(component_levels={name: "INFO"})

    assert configured.component_levels == {name: "info"}


@pytest.mark.parametrize(
    "name",
    [
        "pda_api.server",
        "pda_logging.sink.rotation",
        "pda_worker.notify",
    ],
)
def test_component_levels_accepts_pda_dotted_sub_loggers(name: str) -> None:
    configured = _logging(component_levels={name: "debug"})

    assert configured.component_levels == {name: "debug"}


@pytest.mark.parametrize(
    "name",
    [
        "",
        "root",
        "random_logger",
        "foo.bar",
        "pda_",
        "pda_API",
        "pda_api.",
        "pda_api..server",
        "pda_api-server",
        "pda_api server",
        "Pda_api",
        "x" * 129,
    ],
)
def test_component_levels_rejects_unknown_loggers(name: str) -> None:
    with pytest.raises(ValidationError):
        _logging(component_levels={name: "info"})


def test_component_levels_rejects_invalid_level_value() -> None:
    with pytest.raises(ValidationError):
        _logging(component_levels={"api": "critical"})


@pytest.mark.parametrize("name", sorted(KNOWN_THIRD_PARTY_LOGGERS))
def test_third_party_levels_accepts_known_loggers(name: str) -> None:
    configured = _logging(third_party_levels={name: "WARNING"})

    assert configured.third_party_levels == {name: "warning"}


@pytest.mark.parametrize(
    "name",
    [
        "",
        "root",
        "random_logger",
        "pda_api",
        "uvicorn.foo",
        "httpx.client",
        "aiosqlite.extra",
    ],
)
def test_third_party_levels_rejects_unknown_loggers(name: str) -> None:
    with pytest.raises(ValidationError):
        _logging(third_party_levels={name: "warning"})


@pytest.mark.parametrize("value", ["console", "json"])
def test_logging_format_accepts_supported_values(value: str) -> None:
    assert _logging(format=value).format == value


@pytest.mark.parametrize("value", ["text", "JSON", "", None])
def test_logging_format_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValidationError):
        _logging(format=value)


def test_timestamp_format_only_accepts_iso8601() -> None:
    assert _logging(timestamp_format="iso8601").timestamp_format == "iso8601"

    for value in ("rfc3339", "ISO8601", "", None):
        with pytest.raises(ValidationError):
            _logging(timestamp_format=value)


def test_logging_timezone_accepts_none_and_iana_names() -> None:
    assert _logging().timezone is None
    assert _logging(timezone=None).timezone is None
    assert _logging(timezone="Asia/Seoul").timezone == "Asia/Seoul"
    assert _logging(timezone="  Europe/Berlin  ").timezone == "Europe/Berlin"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "KST",
        "Mars/Phobos",
        "+09:00",
        "Asia/Seoul\nUTC",
        "A" * 65,
    ],
)
def test_logging_timezone_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValidationError):
        _logging(timezone=value)


@pytest.mark.parametrize("field", ["file", "content_file"])
def test_logging_paths_accept_none_and_paths(field: str) -> None:
    assert getattr(_logging(**{field: None}), field) is None
    assert (
        getattr(_logging(**{field: "./deploy/logs/server.log"}), field)
        == "./deploy/logs/server.log"
    )


@pytest.mark.parametrize("field", ["file", "content_file"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "\t",
        "logs/server.log\n",
        "logs\x00/server.log",
        "logs\x1b/server.log",
        "x" * 4097,
    ],
)
def test_logging_paths_reject_empty_or_control_characters(
    field: str, value: str
) -> None:
    with pytest.raises(ValidationError):
        _logging(**{field: value})


@pytest.mark.parametrize(
    ("field", "low", "high"),
    [
        ("max_bytes", 1024, 1_073_741_824),
        ("backup_count", 0, 100),
        ("retention_days", 1, 3650),
        ("max_field_length", 64, 65536),
        ("max_line_bytes", 256, 1_048_576),
    ],
)
def test_logging_numeric_bounds(field: str, low: int, high: int) -> None:
    assert getattr(_logging(**{field: low}), field) == low
    assert getattr(_logging(**{field: high}), field) == high

    for invalid in (low - 1, high + 1):
        with pytest.raises(ValidationError):
            _logging(**{field: invalid})


def test_logging_retention_days_defaults_to_none() -> None:
    assert _logging().retention_days is None
    assert _logging(retention_days=None).retention_days is None


@pytest.mark.parametrize("value", ["off", 0.0, 0.25, 1.0])
def test_logging_sampling_accepts_off_or_fraction(value: object) -> None:
    assert _logging(sampling=value).sampling == value


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        -0.01,
        1.01,
        float("nan"),
        float("inf"),
        float("-inf"),
        "always",
        "",
        None,
    ],
)
def test_logging_sampling_rejects_booleans_and_invalid_values(value: object) -> None:
    with pytest.raises(ValidationError):
        _logging(sampling=value)


def test_content_toggles_default_off() -> None:
    cfg = ServerLoggingConfig()

    for field in _CONTENT_TOGGLE_FIELDS:
        assert getattr(cfg, field) is False
    assert cfg.tool_io_scope == "off"


@pytest.mark.parametrize("enabled", _CONTENT_TOGGLE_FIELDS)
def test_content_toggles_are_independent(enabled: str) -> None:
    cfg = _logging(**{enabled: True})

    assert getattr(cfg, enabled) is True
    for other in _CONTENT_TOGGLE_FIELDS:
        if other != enabled:
            assert getattr(cfg, other) is False
    assert cfg.tool_io_scope == "off"


@pytest.mark.parametrize("scope", ["off", "args", "result", "both"])
def test_tool_io_scope_values_do_not_enable_tool_io(scope: str) -> None:
    cfg = _logging(tool_io_scope=scope)

    assert cfg.tool_io_scope == scope
    assert cfg.log_tool_io is False
    for field in _CONTENT_TOGGLE_FIELDS:
        assert getattr(cfg, field) is False


def test_tool_io_scope_rejects_invalid_values() -> None:
    for value in ("all", "args+result", "", None):
        with pytest.raises(ValidationError):
            _logging(tool_io_scope=value)


def test_server_env_config_defaults_leave_nested_logging_absent() -> None:
    cfg = _server()

    assert cfg.logging is None
    assert cfg.resolved_logging == ServerLoggingConfig()
    assert cfg.chat_logging is False
    assert cfg.debug is False
    assert cfg.log_file is None
    assert cfg.log_max_bytes == 10 * 1024 * 1024
    assert cfg.log_backup_count == 5


def test_server_env_config_accepts_nested_logging_section() -> None:
    cfg = _server(
        logging={
            "level": "DEBUG",
            "component_levels": {"pda_worker": "debug"},
            "third_party_levels": {"aiosqlite": "warning"},
            "format": "json",
            "file": "./deploy/logs/server.log",
            "chat_logging": True,
        },
        chat_logging=True,
        log_file="legacy.log",
        log_max_bytes=2048,
        log_backup_count=1,
        debug=True,
    )

    assert cfg.logging is not None
    assert cfg.logging.level == "debug"
    assert cfg.logging.component_levels == {"pda_worker": "debug"}
    assert cfg.logging.third_party_levels == {"aiosqlite": "warning"}
    assert cfg.logging.format == "json"
    assert cfg.logging.file == "./deploy/logs/server.log"
    assert cfg.logging.chat_logging is True
    assert cfg.resolved_logging == cfg.logging
    assert cfg.chat_logging is True
    assert cfg.log_file == Path("legacy.log")
    assert cfg.log_max_bytes == 2048
    assert cfg.log_backup_count == 1
    assert cfg.debug is True


def test_server_env_config_rejects_invalid_nested_logging() -> None:
    with pytest.raises(ValidationError):
        _server(logging={"level": "critical"})
    with pytest.raises(ValidationError):
        _server(logging={"unknown": True})
    with pytest.raises(ValidationError):
        _server(logging="debug")


def test_server_env_config_still_forbids_unknown_top_level_fields() -> None:
    with pytest.raises(ValidationError):
        _server(unknown_key=True)


def test_server_env_config_round_trips_nested_logging() -> None:
    cfg = _server(logging={"level": "warning", "sampling": 0.5})

    dumped = cfg.model_dump(mode="json")
    assert dumped["logging"]["level"] == "warning"
    assert dumped["logging"]["sampling"] == 0.5
    assert dumped["logging"]["file"] is None
    assert ServerEnvConfig.model_validate(dumped) == cfg

    rendered = cfg.model_dump(mode="json", exclude_none=True)
    assert "file" not in rendered["logging"]
    assert "timezone" not in rendered["logging"]
    assert "content_file" not in rendered["logging"]
    assert ServerEnvConfig.model_validate(rendered) == cfg


def test_legacy_only_config_omits_nested_logging_from_rendered_yaml() -> None:
    cfg = _server(
        debug=True,
        chat_logging=True,
        log_file="./deploy/logs/legacy.log",
    )

    assert cfg.logging is None

    rendered = render_install_yaml(InstallConfig(server=cfg))
    data = yaml.safe_load(rendered)

    assert "logging" not in data["server"]
    assert data["server"]["debug"] is True
    assert data["server"]["chat_logging"] is True
    assert Path(data["server"]["log_file"]) == Path("./deploy/logs/legacy.log")


def test_explicit_empty_logging_section_validates_with_defaults() -> None:
    cfg = _server(logging={})

    assert cfg.logging is not None
    assert cfg.logging == ServerLoggingConfig()
    assert cfg.resolved_logging == cfg.logging

    rendered = cfg.model_dump(mode="json", exclude_none=True)
    assert rendered["logging"] == ServerLoggingConfig().model_dump(
        mode="json", exclude_none=True
    )
    assert ServerEnvConfig.model_validate(rendered) == cfg

    data = yaml.safe_load(render_install_yaml(InstallConfig(server=cfg)))
    assert data["server"]["logging"]["level"] == "info"
    assert data["server"]["logging"]["chat_logging"] is False
