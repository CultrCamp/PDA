"""Server-owned local mail MCP runtime resolution (spec §4.3, issue #301)."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest

from pda_api import mail_mcp
from pda_api.mail_mcp import (
    MailMCPRuntimeError,
    build_mail_mcp_stdio_spec,
    resolve_mail_mcp_config_path,
    resolve_mail_mcp_executable,
)
from pda_api.server import create_server_app
from pda_persistence.env_config import ServerEnvConfig


def _patch_executable_lookup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    scripts: Path,
    found: str | None,
) -> None:
    monkeypatch.setattr(mail_mcp.sysconfig, "get_path", lambda name: str(scripts))
    monkeypatch.setattr(mail_mcp.shutil, "which", lambda *_args, **_kwargs: found)


def test_resolve_mail_mcp_executable_accepts_trusted_scripts_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    executable = scripts / "pda-mail-mcp"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    _patch_executable_lookup(monkeypatch, scripts=scripts, found=str(executable))
    assert resolve_mail_mcp_executable() == str(executable.resolve())


def test_resolve_mail_mcp_executable_rejects_untrusted_scripts_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    outside = tmp_path / "elsewhere" / "pda-mail-mcp"
    outside.parent.mkdir()
    outside.write_text("#!/bin/sh\n", encoding="utf-8")
    _patch_executable_lookup(monkeypatch, scripts=scripts, found=str(outside))
    assert resolve_mail_mcp_executable() is None


def test_resolve_mail_mcp_executable_returns_none_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    _patch_executable_lookup(monkeypatch, scripts=scripts, found=None)
    assert resolve_mail_mcp_executable() is None


def test_resolve_mail_mcp_config_path_resolves_relative_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("schema_version: 1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert resolve_mail_mcp_config_path("config.yaml") == config.resolve()


def test_resolve_mail_mcp_config_path_uses_configured_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "configured.yaml"
    config.write_text("schema_version: 1\n", encoding="utf-8")
    monkeypatch.setenv("PDA_CONFIG_FILE", str(config))
    assert resolve_mail_mcp_config_path(None) == config.resolve()


def test_resolve_mail_mcp_config_path_returns_none_for_missing_or_directory(
    tmp_path: Path,
) -> None:
    assert resolve_mail_mcp_config_path(tmp_path / "missing.yaml") is None
    assert resolve_mail_mcp_config_path(tmp_path) is None


def test_build_mail_mcp_stdio_spec_uses_absolute_paths_and_account_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("schema_version: 1\n", encoding="utf-8")
    executable = tmp_path / "pda-mail-mcp"
    monkeypatch.setattr(
        mail_mcp, "resolve_mail_mcp_executable", lambda: str(executable)
    )
    first = UUID("00000000-0000-0000-0000-000000000001")
    second = UUID("00000000-0000-0000-0000-000000000002")
    spec = build_mail_mcp_stdio_spec(config, [second, first, second])
    assert spec.command == str(executable)
    assert spec.args == (
        "--transport",
        "stdio",
        "--config",
        str(config.resolve()),
        "--account-id",
        str(first),
        "--account-id",
        str(second),
    )
    assert spec.cwd is None


def test_build_mail_mcp_stdio_spec_without_account_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("schema_version: 1\n", encoding="utf-8")
    monkeypatch.setattr(
        mail_mcp, "resolve_mail_mcp_executable", lambda: "/trusted/pda-mail-mcp"
    )
    spec = build_mail_mcp_stdio_spec(config)
    assert spec.args == (
        "--transport",
        "stdio",
        "--config",
        str(config.resolve()),
    )
    assert spec.cwd is None


def test_build_mail_mcp_stdio_spec_rejects_missing_executable_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mail_mcp, "resolve_mail_mcp_executable", lambda: None)
    secret_config = tmp_path / "secret-token-value" / "config.yaml"
    with pytest.raises(MailMCPRuntimeError) as exc_info:
        build_mail_mcp_stdio_spec(secret_config)
    error = exc_info.value
    assert error.code == "mail_mcp_executable_unavailable"
    assert str(error) == "mail_mcp_executable_unavailable"
    assert str(tmp_path) not in str(error)
    assert "secret-token-value" not in str(error)
    assert "secret-token-value" not in error.code


def test_build_mail_mcp_stdio_spec_rejects_missing_config_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        mail_mcp, "resolve_mail_mcp_executable", lambda: "/trusted/pda-mail-mcp"
    )
    secret_config = tmp_path / "secret-token-value" / "config.yaml"
    with pytest.raises(MailMCPRuntimeError) as exc_info:
        build_mail_mcp_stdio_spec(secret_config)
    error = exc_info.value
    assert error.code == "mail_mcp_config_unavailable"
    assert str(error) == "mail_mcp_config_unavailable"
    assert str(tmp_path) not in str(error)
    assert "secret-token-value" not in str(error)
    assert "secret-token-value" not in error.code


def _server_config() -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "auth_mode": "disabled",
            "mcp_command_allowlist": ("python",),
        }
    )


def test_server_command_allowlist_includes_resolved_mail_mcp_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr("pda_api.server.resolve_bundled_command", lambda: None)
    monkeypatch.setattr(
        "pda_api.server.resolve_mail_mcp_executable",
        lambda: "/trusted/scripts/pda-mail-mcp",
    )
    app = create_server_app(_server_config(), config_path=config_path)
    assert "/trusted/scripts/pda-mail-mcp" in app.state.mcp_command_allowlist
    assert app.state.mail_mcp_command == "/trusted/scripts/pda-mail-mcp"
    assert app.state.install_config_path == config_path.resolve()


def test_server_command_allowlist_omits_unavailable_mail_mcp_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr("pda_api.server.resolve_bundled_command", lambda: None)
    monkeypatch.setattr("pda_api.server.resolve_mail_mcp_executable", lambda: None)
    app = create_server_app(_server_config(), config_path=config_path)
    assert app.state.mcp_command_allowlist == frozenset({"python"})
    assert app.state.mail_mcp_command is None
