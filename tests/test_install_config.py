import os
import stat
from pathlib import Path

import pytest
import yaml

from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    render_install_yaml,
    write_install_config,
)

SECRET = "sk-install-config-secret-value-never-log"


def _server(**overrides: str) -> ServerEnvConfig:
    data = {
        "postgres_dsn": "postgresql://owner:db-secret@db.example.test:5432/pda",
        "origin": "https://companion.example.test",
        "timezone": "Asia/Seoul",
    }
    data.update(overrides)
    return ServerEnvConfig.model_validate(data)


def _config() -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=_server(),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm", "embedding"],
                capability_models={"llm": "model-a", "embedding": "embed-a"},
                api_key=SECRET,
                queue={"concurrency": 2, "buffer_size": 4},
            ),
        ),
    )


def test_install_config_round_trips_and_excludes_unrelated_data(tmp_path: Path) -> None:
    path = tmp_path / "deploy" / "config.yaml"
    config = _config()
    write_install_config(path, config)

    loaded = load_install_config(path)
    assert loaded == config
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(raw) == {"schema_version", "server", "providers"}
    assert raw["schema_version"] == 1
    assert raw["server"]["postgres_dsn"] == (
        "postgresql://owner:db-secret@db.example.test:5432/pda"
    )
    assert raw["providers"][0]["api_key"] == SECRET
    for forbidden in ("characters", "voice", "memory", "experience", "personal"):
        assert forbidden not in raw
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_install_config_reports_distinct_errors_without_secret_values(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(InstallConfigError) as missing_error:
        load_install_config(missing)
    assert missing_error.value.code == "config_missing"

    corrupt = tmp_path / "corrupt.yaml"
    corrupt.write_text("server: [unterminated", encoding="utf-8")
    with pytest.raises(InstallConfigError) as corrupt_error:
        load_install_config(corrupt)
    assert corrupt_error.value.code == "config_corrupt"

    unsupported = tmp_path / "unsupported.yaml"
    unsupported.write_text(
        yaml.safe_dump({"schema_version": 99, "server": {}}), encoding="utf-8"
    )
    with pytest.raises(InstallConfigError) as version_error:
        load_install_config(unsupported)
    assert version_error.value.code == "unsupported_schema_version"

    missing_version = tmp_path / "missing-version.yaml"
    missing_version.write_text(
        yaml.safe_dump({"server": {"postgres_dsn": "postgresql://db.test/pda"}}),
        encoding="utf-8",
    )
    with pytest.raises(InstallConfigError) as missing_version_error:
        load_install_config(missing_version)
    assert missing_version_error.value.code == "invalid_config"
    assert missing_version_error.value.fields == [
        {"field": "schema_version", "message": "Field required"}
    ]

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_dsn": f"not-a-dsn {SECRET}",
                    "origin": "http://insecure.example.test",
                    "timezone": "Mars/Phobos",
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InstallConfigError) as invalid_error:
        load_install_config(invalid)
    assert invalid_error.value.code == "invalid_config"
    assert SECRET not in str(invalid_error.value)
    assert SECRET not in str(invalid_error.value.fields)
    fields = {item["field"] for item in invalid_error.value.fields}
    assert {"server.postgres_dsn", "server.origin", "server.timezone"} <= fields


def test_install_config_validation_rejects_inconsistent_provider(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        InstallProviderConfig(
            provider_key="bad",
            adapter_type="openai_compatible",
            endpoint="https://llm.example.test/v1",
            capabilities=["decision"],
        )
    with pytest.raises(ValueError):
        InstallProviderConfig(
            provider_key="bad key",
            adapter_type="openai_compatible",
            endpoint="https://llm.example.test/v1",
        )
    rendered = render_install_yaml(_config())
    assert "schema_version: 1" in rendered
    assert "api_key:" in rendered


def test_install_config_write_failure_preserves_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("previous: content\n", encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError):
        write_install_config(path, _config())
    assert path.read_text(encoding="utf-8") == "previous: content\n"
    assert [item.name for item in tmp_path.iterdir()] == ["config.yaml"]


def test_install_config_invalid_render_preserves_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("previous: content\n", encoding="utf-8")
    monkeypatch.setattr(
        "pda_persistence.install_config.render_install_yaml",
        lambda _config: "schema_version: 2\n",
    )
    with pytest.raises(InstallConfigError) as error:
        write_install_config(path, _config())
    assert error.value.code == "invalid_config"
    assert path.read_text(encoding="utf-8") == "previous: content\n"


def test_server_env_config_validates_connection_fields() -> None:
    for overrides in (
        {"origin": "http://insecure.example.test"},
        {"origin": "https://example.test/path"},
        {"origin": "https://example.test:not-a-port"},
        {"timezone": "Mars/Phobos"},
        {"postgres_dsn": "mysql://user:pass@db.example.test/app"},
        {"postgres_dsn": "postgresql://user:pass@db.example.test:not-a-port/app"},
        {"redis_url": "http://redis.example.test:6379/0"},
        {"redis_url": "redis://redis.example.test:not-a-port/0"},
        {"redis_url": "redis://redis.example.test:6379/not-a-db"},
    ):
        with pytest.raises(ValueError):
            _server(**overrides)
    config = _server(redis_url="rediss://:redis-secret@redis.example.test:6380/2")
    assert config.redis_url == "rediss://:redis-secret@redis.example.test:6380/2"
