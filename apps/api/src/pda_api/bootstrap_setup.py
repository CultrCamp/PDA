"""First-boot setup app served when no install YAML exists (ADR-026).

The setup page must be reachable before PostgreSQL/Redis are configured, so this
app has no database dependency. It authenticates setup requests with the
one-time setup token printed once to stdout for the operator and never written
to a file, and stores the initial install YAML atomically before the server
restarts with the full app.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from pda_api.main import create_app
from pda_api.setup import (
    ServerConnectionInput,
    ServerValidationResponse,
    SetupError,
    validate_server_connection,
)
from pda_api.setup_token import (
    SETUP_TOKEN_TTL_SECONDS,
    announce_setup_token,
    hash_setup_token,
    verify_setup_token,
)
from pda_api.static_routes import install_pwa_static_routes
from pda_persistence.env_config import DEFAULT_ORIGIN, DEFAULT_TIMEZONE
from pda_persistence.install_config import (
    INSTALL_SCHEMA_VERSION,
    InstallConfig,
    InstallConfigError,
    write_install_config,
)

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[4]
_SETUP_TOKEN_INVALID_MESSAGE = "Setup Token을 확인해 주세요."
_SETUP_TOKEN_EXPIRED_MESSAGE = (
    "Setup Token이 만료되었습니다. 서버를 다시 시작해 새 Setup Token을 발급받아 주세요."
)


def _loopback_host_aliases(origin: str) -> set[str]:
    """Return the origin netloc plus its loopback host alias with the same port."""
    parsed = urlsplit(origin)
    aliases = {parsed.netloc}
    if parsed.hostname == "localhost":
        alias = "127.0.0.1"
    elif parsed.hostname == "127.0.0.1":
        alias = "localhost"
    else:
        return aliases
    port = parsed.port
    aliases.add(f"{alias}:{port}" if port is not None else alias)
    return aliases


class BootstrapDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str
    timezone: str
    auth_mode: Literal["enforce", "disabled"]


class BootstrapStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: bool
    schema_version: int
    config_file: str
    defaults: BootstrapDefaults
    token_expired: bool
    token_guidance: str | None


class BootstrapCompleteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    saved: Literal[True] = True
    schema_version: int
    restarting: bool


def create_bootstrap_setup_app(
    *,
    config_path: Path,
    dist_path: Path | None = None,
    models_path: Path | None = None,
    on_saved: Callable[[], None] | None = None,
    token_ttl_seconds: float = SETUP_TOKEN_TTL_SECONDS,
) -> FastAPI:
    """Serve the setup page and first-boot DB/Redis configuration without a config file."""
    resolved_dist = dist_path or (ROOT / "apps/web/dist")
    resolved_models = models_path or (ROOT / "apps/web/public/models")
    raw_token = secrets.token_urlsafe(32)
    token_hash: str | None = hash_setup_token(raw_token)
    announce_setup_token(raw_token)
    del raw_token
    expires_at = time.monotonic() + token_ttl_seconds
    consumed = False
    in_flight = False
    token_lock = threading.Lock()
    expected_origin = urlsplit(DEFAULT_ORIGIN)
    allowed_hosts = _loopback_host_aliases(DEFAULT_ORIGIN)
    logger.warning(
        "bootstrap_setup_required config_file=%s token=stdout",
        config_path.name,
    )

    app = create_app(origin=DEFAULT_ORIGIN)

    @app.exception_handler(SetupError)
    async def handle_setup_error(request: Request, exc: SetupError) -> JSONResponse:
        payload: dict[str, object] = {
            "code": exc.code,
            "message": exc.message,
            "trace_id": str(getattr(request.state, "trace_id", "")),
        }
        if exc.fields:
            payload["fields"] = [item.model_dump() for item in exc.fields]
        return JSONResponse(payload, status_code=exc.status_code)

    def require_bootstrap_boundary(request: Request) -> None:
        host = request.headers.get("host")
        if request.url.scheme != expected_origin.scheme or host not in allowed_hosts:
            raise SetupError(
                403, "origin_denied", "이 페이지에서 요청을 보낼 수 없습니다."
            )
        origin = request.headers.get("origin")
        if origin is not None and origin != f"{expected_origin.scheme}://{host}":
            raise SetupError(
                403, "origin_denied", "이 페이지에서 요청을 보낼 수 없습니다."
            )
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            raise SetupError(
                403, "origin_denied", "이 페이지에서 요청을 보낼 수 없습니다."
            )

    def require_setup_token(request: Request) -> None:
        provided = request.headers.get("x-setup-token", "")
        now = time.monotonic()
        with token_lock:
            if consumed or token_hash is None:
                raise SetupError(
                    401, "setup_token_invalid", _SETUP_TOKEN_INVALID_MESSAGE
                )
            if now >= expires_at:
                raise SetupError(
                    401, "setup_token_expired", _SETUP_TOKEN_EXPIRED_MESSAGE
                )
            if not verify_setup_token(provided, token_hash):
                raise SetupError(
                    401, "setup_token_invalid", _SETUP_TOKEN_INVALID_MESSAGE
                )

    def claim_completion() -> None:
        nonlocal in_flight
        with token_lock:
            if consumed:
                if config_path.exists():
                    raise SetupError(
                        409,
                        "setup_already_configured",
                        "서버 설정이 이미 저장되어 있습니다.",
                    )
                raise SetupError(
                    401, "setup_token_invalid", _SETUP_TOKEN_INVALID_MESSAGE
                )
            if in_flight:
                raise SetupError(
                    409,
                    "setup_in_progress",
                    "서버 설정을 저장하는 중입니다.",
                )
            in_flight = True

    @app.get("/api/v1/setup/bootstrap/status")
    async def bootstrap_status() -> BootstrapStatusResponse:
        required = not config_path.exists()
        with token_lock:
            token_expired = (
                required
                and not consumed
                and token_hash is not None
                and time.monotonic() >= expires_at
            )
        return BootstrapStatusResponse(
            required=required,
            schema_version=INSTALL_SCHEMA_VERSION,
            config_file=config_path.name,
            defaults=BootstrapDefaults(
                origin=DEFAULT_ORIGIN,
                timezone=DEFAULT_TIMEZONE,
                auth_mode="enforce",
            ),
            token_expired=token_expired,
            token_guidance=_SETUP_TOKEN_EXPIRED_MESSAGE if token_expired else None,
        )

    @app.post("/api/v1/setup/bootstrap/validate")
    async def validate_bootstrap(
        request: Request, body: ServerConnectionInput
    ) -> ServerValidationResponse:
        require_bootstrap_boundary(request)
        require_setup_token(request)
        _, errors = await validate_server_connection(None, body)
        return ServerValidationResponse(valid=not errors, errors=errors)

    @app.post("/api/v1/setup/bootstrap/complete")
    async def complete_bootstrap(
        request: Request, body: ServerConnectionInput
    ) -> BootstrapCompleteResponse:
        nonlocal consumed, in_flight, token_hash
        require_bootstrap_boundary(request)
        if config_path.exists():
            raise SetupError(
                409,
                "setup_already_configured",
                "서버 설정이 이미 저장되어 있습니다.",
            )
        require_setup_token(request)
        claim_completion()
        try:
            server, errors = await validate_server_connection(None, body)
            if server is None or errors:
                raise SetupError(
                    422,
                    "invalid_server_config",
                    "서버 연결 정보를 확인해 주세요.",
                    errors,
                )
            install = InstallConfig(
                schema_version=INSTALL_SCHEMA_VERSION,
                server=server,
                providers=(),
            )
            try:
                write_install_config(config_path, install)
            except InstallConfigError:
                logger.error("bootstrap_config_invalid")
                raise SetupError(
                    500,
                    "install_config_invalid",
                    "설치용 설정을 검증하지 못했습니다.",
                ) from None
            except OSError:
                logger.error("bootstrap_config_write_failed")
                raise SetupError(
                    500,
                    "install_config_write_failed",
                    "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다.",
                ) from None
        except BaseException:
            with token_lock:
                in_flight = False
            raise
        with token_lock:
            consumed = True
            token_hash = None
            in_flight = False
        logger.info("bootstrap_setup_saved schema_version=%s", INSTALL_SCHEMA_VERSION)
        if on_saved is not None:
            on_saved()
        return BootstrapCompleteResponse(
            schema_version=INSTALL_SCHEMA_VERSION,
            restarting=on_saved is not None,
        )

    install_pwa_static_routes(
        app,
        dist_path=resolved_dist,
        models_path=resolved_models,
        public_fallback_dir=ROOT / "apps/web/public",
        bootstrap_shell=True,
    )
    return app
