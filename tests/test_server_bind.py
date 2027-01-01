"""Tests for server listen address selection and the explicit --host/--port options."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pda_api import server as server_module
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, InstallConfigError


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://localhost:9444", ("127.0.0.1", 9444)),
        ("https://127.0.0.1:9444", ("127.0.0.1", 9444)),
        ("https://pda.example.test:9444", ("0.0.0.0", 9444)),
        ("https://pda.example.test", ("0.0.0.0", 9444)),
        ("https://pda.example.test:8443", ("0.0.0.0", 9444)),
    ],
)
def test_listen_address_derives_bind_host_from_origin(
    origin: str, expected: tuple[str, int]
) -> None:
    assert server_module._listen_address(origin) == expected


def test_listen_address_uses_explicit_port() -> None:
    address = server_module._listen_address(
        "https://pda.example.test:8443", None, 10444
    )
    assert address == ("0.0.0.0", 10444)


def test_listen_address_prefers_explicit_bind_host() -> None:
    assert server_module._listen_address("https://localhost:9444", "0.0.0.0") == (
        "0.0.0.0",
        9444,
    )


def _install_config(origin: str) -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "pda",
                "postgres_username": "owner",
                "origin": origin,
            }
        ),
        providers=(),
    )


def _patch_main_dependencies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        server_module,
        "resolve_config_path",
        lambda explicit=None: tmp_path / "config.yaml",
    )
    monkeypatch.setattr(
        server_module,
        "_ensure_localhost_cert",
        lambda _directory: (tmp_path / "key.pem", tmp_path / "cert.pem"),
    )
    monkeypatch.setattr(
        server_module, "configure_logging", lambda *args, **kwargs: None
    )


def test_main_uses_explicit_host_for_configured_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = _install_config("https://localhost:9444")
    _patch_main_dependencies(tmp_path, monkeypatch)
    monkeypatch.setattr(
        server_module, "load_install_config_for_boot", lambda _path: install
    )
    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    run_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_module.uvicorn,
        "run",
        lambda *args, **kwargs: run_calls.append(kwargs),
    )

    server_module.main(["--config", str(tmp_path / "config.yaml"), "--host", "0.0.0.0"])

    assert len(run_calls) == 1
    assert run_calls[0]["host"] == "0.0.0.0"
    assert run_calls[0]["port"] == 9444


def test_main_uses_explicit_port_for_configured_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = _install_config("https://localhost:9444")
    _patch_main_dependencies(tmp_path, monkeypatch)
    monkeypatch.setattr(
        server_module, "load_install_config_for_boot", lambda _path: install
    )
    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    run_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_module.uvicorn,
        "run",
        lambda *args, **kwargs: run_calls.append(kwargs),
    )

    server_module.main(["--config", str(tmp_path / "config.yaml"), "--port=10444"])

    assert len(run_calls) == 1
    assert run_calls[0]["port"] == 10444


def test_main_defaults_port_to_9444_ignoring_origin_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = _install_config("https://pda.example.test:8443")
    _patch_main_dependencies(tmp_path, monkeypatch)
    monkeypatch.setattr(
        server_module, "load_install_config_for_boot", lambda _path: install
    )
    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    run_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_module.uvicorn,
        "run",
        lambda *args, **kwargs: run_calls.append(kwargs),
    )

    server_module.main(["--config", str(tmp_path / "config.yaml")])

    assert len(run_calls) == 1
    assert run_calls[0]["port"] == 9444


def test_main_uses_explicit_host_and_port_for_bootstrap_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_main_dependencies(tmp_path, monkeypatch)

    def missing_config(_path: Path) -> InstallConfig:
        raise InstallConfigError("config_missing", "missing")

    monkeypatch.setattr(server_module, "load_install_config_for_boot", missing_config)
    calls: list[tuple[str | None, int | None]] = []

    def fake_bootstrap(
        yaml_path: Path,
        key_path: Path,
        cert_path: Path,
        bind_host: str | None = None,
        port: int | None = None,
    ) -> bool:
        calls.append((bind_host, port))
        return False

    monkeypatch.setattr(server_module, "_run_bootstrap_setup", fake_bootstrap)

    server_module.main(
        [
            "--config",
            str(tmp_path / "config.yaml"),
            "--host",
            "0.0.0.0",
            "--port=10444",
        ]
    )

    assert calls == [("0.0.0.0", 10444)]


def test_run_bootstrap_setup_uses_explicit_host_and_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        server_module, "create_bootstrap_setup_app", lambda **kwargs: object()
    )
    captured: dict[str, Any] = {}

    class FakeServer:
        def __init__(self, config: Any) -> None:
            captured["config"] = config

        def run(self) -> None:
            pass

    monkeypatch.setattr(server_module.uvicorn, "Server", FakeServer)

    saved = server_module._run_bootstrap_setup(
        tmp_path / "config.yaml",
        tmp_path / "key.pem",
        tmp_path / "cert.pem",
        "0.0.0.0",
        10444,
    )

    assert saved is False
    assert captured["config"].host == "0.0.0.0"
    assert captured["config"].port == 10444
