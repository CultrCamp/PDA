import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_api.runtime_info import (
    configure_runtime_info,
    resolve_git_hash,
)
from pda_api.server import create_server_app
from pda_persistence.env_config import ServerEnvConfig
from test_auth import Authenticator, fixture, setup

ORIGIN = "https://testserver"


def test_runtime_endpoint_defaults_to_non_debug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(_root: Path) -> str | None:
        raise AssertionError("git hash must not be resolved outside debug mode")

    async def authorize(_request):
        return uuid4()

    monkeypatch.setattr("pda_api.runtime_info.resolve_git_hash", unexpected)
    with TestClient(
        create_app(authorize=authorize, origin=ORIGIN), base_url=ORIGIN
    ) as client:
        response = client.get("/api/v1/runtime")
    assert response.status_code == 200
    assert response.json() == {"debug": False, "git_hash": None}


def test_runtime_endpoint_requires_authentication_when_auth_enabled() -> None:
    app, _store, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        anonymous = client.get("/api/v1/runtime")
        assert anonymous.status_code == 401
        assert anonymous.json()["code"] == "auth_required"

        assert setup(client, token, Authenticator()).status_code == 200
        authenticated = client.get("/api/v1/runtime")
        assert authenticated.status_code == 200
        assert authenticated.json() == {"debug": False, "git_hash": None}


def test_runtime_endpoint_hides_debug_hash_before_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pda_api.runtime_info.resolve_git_hash", lambda _root: "c25df2")
    app, _store, token = fixture()
    configure_runtime_info(app, debug=True)
    with TestClient(app, base_url=ORIGIN) as client:
        anonymous = client.get("/api/v1/runtime")
        assert anonymous.status_code == 401
        assert "c25df2" not in anonymous.text

        assert setup(client, token, Authenticator()).status_code == 200
        authenticated = client.get("/api/v1/runtime")
        assert authenticated.status_code == 200
        assert authenticated.json() == {"debug": True, "git_hash": "c25df2"}


def test_runtime_endpoint_resolves_current_git_hash_in_debug_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashes = iter(("c25df2", "91effa"))
    roots: list[Path] = []

    def fake_resolve(root: Path) -> str:
        roots.append(root)
        return next(hashes)

    async def authorize(_request):
        return uuid4()

    monkeypatch.setattr("pda_api.runtime_info.resolve_git_hash", fake_resolve)
    app = create_app(authorize=authorize, origin=ORIGIN)
    configure_runtime_info(app, debug=True)
    with TestClient(app, base_url=ORIGIN) as client:
        first = client.get("/api/v1/runtime")
        second = client.get("/api/v1/runtime")
    assert first.status_code == 200
    assert first.json() == {"debug": True, "git_hash": "c25df2"}
    assert second.json() == {"debug": True, "git_hash": "c25df2"}
    assert len(roots) == 1
    assert (roots[0] / "pyproject.toml").is_file()


def test_resolve_git_hash_returns_first_six_hex_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("git_hash", raising=False)
    recorded: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        recorded["command"] = command
        recorded.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="C25DF28\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert resolve_git_hash(tmp_path) == "c25df2"
    assert recorded["command"] == ["git", "rev-parse", "--short", "HEAD"]
    assert recorded["cwd"] == tmp_path
    assert recorded["check"] is False


def test_resolve_git_hash_uses_environment_value_without_calling_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("git_hash", " C25DF28 ")

    def unexpected(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise AssertionError("git must not run when git_hash is set")

    monkeypatch.setattr(subprocess, "run", unexpected)
    assert resolve_git_hash(tmp_path) == "c25df2"


def test_resolve_git_hash_rejects_invalid_environment_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("git_hash", "zzzzzz")

    def unexpected(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise AssertionError("git must not run when git_hash is set")

    monkeypatch.setattr(subprocess, "run", unexpected)
    assert resolve_git_hash(tmp_path) is None


def test_resolve_git_hash_falls_back_when_environment_value_is_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("git_hash", "   ")
    recorded: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        recorded["command"] = command
        return SimpleNamespace(returncode=0, stdout="C25DF28\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert resolve_git_hash(tmp_path) == "c25df2"
    assert recorded["command"] == ["git", "rev-parse", "--short", "HEAD"]


def test_resolve_git_hash_returns_none_on_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("git_hash", raising=False)

    def missing_git(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", missing_git)
    assert resolve_git_hash(tmp_path) is None

    def timed_out(*_args: object, **_kwargs: object) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(["git"], 5)

    monkeypatch.setattr(subprocess, "run", timed_out)
    assert resolve_git_hash(tmp_path) is None

    for result in (
        SimpleNamespace(returncode=128, stdout=""),
        SimpleNamespace(returncode=0, stdout="not-a-hash\n"),
        SimpleNamespace(returncode=0, stdout="c25df\n"),
        SimpleNamespace(returncode=0, stdout="c25df2g\n"),
    ):
        monkeypatch.setattr(subprocess, "run", lambda *_a, _r=result, **_k: _r)
        assert resolve_git_hash(tmp_path) is None


def _config(tmp_path: Path, *, debug: bool) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "origin": ORIGIN,
            "chat_keys_ref": tmp_path / "chat-keys.json",
            "provider_keys_ref": tmp_path / "provider-keys.json",
            "provider_slot_root": tmp_path / "slots",
            "mcp_schedule_data_dir": tmp_path / "schedule",
            "vapid_keys_ref": tmp_path / "vapid-keys.json",
            "debug": debug,
        }
    )


def test_server_app_passes_debug_flag_to_runtime_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    def fake_resolve(root: Path) -> str:
        calls.append(root)
        return "c25df2"

    async def authorize(_request, *, revalidate: bool = False):
        return uuid4()

    monkeypatch.setattr("pda_api.runtime_info.resolve_git_hash", fake_resolve)
    app = create_server_app(
        _config(tmp_path, debug=True), config_path=tmp_path / "config.yaml"
    )
    assert app.state.runtime_debug is True
    app.state.auth = SimpleNamespace(authorize=authorize)
    client = TestClient(app, base_url=ORIGIN)
    try:
        first = client.get("/api/v1/runtime")
        second = client.get("/api/v1/runtime")
    finally:
        client.close()
    assert first.status_code == 200
    assert first.json() == {"debug": True, "git_hash": "c25df2"}
    assert second.json() == {"debug": True, "git_hash": "c25df2"}
    assert len(calls) == 1

    release = create_server_app(
        _config(tmp_path, debug=False), config_path=tmp_path / "config.yaml"
    )
    assert release.state.runtime_debug is False
    assert len(calls) == 1
