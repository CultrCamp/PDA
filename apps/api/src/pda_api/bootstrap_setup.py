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
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from pda_api.main import create_app
from pda_api.setup import (
    ServerConnectionInput,
    ServerValidationResponse,
    SetupError,
    SetupFieldError,
    validate_server_connection,
)
from pda_api.setup_token import (
    SETUP_TOKEN_TTL_SECONDS,
    announce_setup_token,
    hash_setup_token,
    verify_setup_token,
)
from pda_api.static_routes import install_pwa_static_routes
from pda_file_storage import (
    FileStorageConfig,
    FileStorageError,
    SystemFileIOConfig,
    build_file_storage_provider,
    default_file_storage_config,
)
from pda_persistence.env_config import (
    DEFAULT_LOCALE,
    DEFAULT_ORIGIN,
    DEFAULT_TIMEZONE,
    validate_locale,
)
from pda_persistence.i18n import (
    resolve_accept_language,
    translate_server_message,
)
from pda_persistence.install_config import (
    INSTALL_SCHEMA_VERSION,
    InstallConfig,
    InstallConfigError,
    write_install_config,
)

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[4]
_FILE_STORAGE_ADAPTER_TAGS = frozenset({"system_file_io", "s3_compatible"})
_FILE_STORAGE_ADAPTER = TypeAdapter(FileStorageConfig)


def _request_locale(request: Request) -> str:
    return resolve_accept_language(request.headers.get("accept-language"))


def _invalid_locale_error(locale: str) -> SetupError:
    message = translate_server_message("invalid_locale", locale)
    return SetupError(
        422,
        "invalid_locale",
        message,
        [SetupFieldError(field="locale", code="invalid_locale", message=message)],
    )


def _bootstrap_locale(body_locale: object, request_locale: str) -> str:
    if body_locale is None:
        return DEFAULT_LOCALE
    if not isinstance(body_locale, str):
        raise _invalid_locale_error(request_locale)
    try:
        return validate_locale(body_locale)
    except ValueError:
        raise _invalid_locale_error(request_locale) from None


class BootstrapDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str
    timezone: str
    auth_mode: Literal["enforce", "disabled"]
    file_storage: SystemFileIOConfig


def _default_file_storage_input() -> dict[str, object]:
    config = default_file_storage_config()
    return {"adapter_type": config.adapter_type, "root_dir": config.root_dir}


class BootstrapInput(ServerConnectionInput):
    model_config = ConfigDict(extra="forbid", frozen=True)

    locale: Any = None
    file_storage: object = Field(default_factory=_default_file_storage_input)

    @model_validator(mode="before")
    @classmethod
    def _accept_server_alias(cls, value: object) -> object:
        if not isinstance(value, dict) or "server" not in value:
            return value
        nested = value.get("server")
        if not isinstance(nested, dict):
            return value
        data = dict(value)
        data.pop("server")
        merged = dict(nested)
        if "locale" in data:
            merged["locale"] = data.pop("locale")
        merged.update(data)
        return merged


def _file_storage_field_errors(
    exc: ValidationError, locale: str
) -> list[SetupFieldError]:
    message = translate_server_message("file_storage.invalid_config", locale)
    errors: list[SetupFieldError] = []
    seen: set[str] = set()
    for item in exc.errors():
        if item.get("type") in {"union_tag_invalid", "union_tag_not_found"}:
            field = "file_storage.adapter_type"
        else:
            location = item.get("loc", ())
            if location and location[0] in _FILE_STORAGE_ADAPTER_TAGS:
                location = location[1:]
            suffix = ".".join(str(part) for part in location)
            field = f"file_storage.{suffix}" if suffix else "file_storage"
        if field in seen:
            continue
        seen.add(field)
        errors.append(
            SetupFieldError(
                field=field,
                code="invalid_file_storage_config",
                message=message,
            )
        )
    return errors


def _file_storage_probe_error(
    code: str, adapter_type: str, locale: str
) -> SetupFieldError:
    if adapter_type == "s3_compatible":
        if code == "not_found":
            return SetupFieldError(
                field="file_storage.bucket",
                code="file_storage_bucket_missing",
                message=translate_server_message(
                    "file_storage.bucket_missing", locale
                ),
            )
        if code == "access_denied":
            return SetupFieldError(
                field="file_storage",
                code="file_storage_access_denied",
                message=translate_server_message(
                    "file_storage.s3_access_denied", locale
                ),
            )
        if code == "timeout":
            return SetupFieldError(
                field="file_storage",
                code="file_storage_timeout",
                message=translate_server_message("file_storage.timeout", locale),
            )
        return SetupFieldError(
            field="file_storage",
            code="file_storage_unreachable",
            message=translate_server_message("file_storage.unreachable", locale),
        )
    if code == "root_unwritable":
        return SetupFieldError(
            field="file_storage.root_dir",
            code="file_storage_root_unwritable",
            message=translate_server_message(
                "file_storage.root_unwritable", locale
            ),
        )
    if code == "access_denied":
        return SetupFieldError(
            field="file_storage.root_dir",
            code="file_storage_access_denied",
            message=translate_server_message("file_storage.access_denied", locale),
        )
    if code == "timeout":
        return SetupFieldError(
            field="file_storage",
            code="file_storage_timeout",
            message=translate_server_message("file_storage.timeout", locale),
        )
    return SetupFieldError(
        field="file_storage",
        code="file_storage_unreachable",
        message=translate_server_message("file_storage.unreachable", locale),
    )


async def validate_file_storage(
    raw: object, locale: str = DEFAULT_LOCALE
) -> tuple[FileStorageConfig | None, list[SetupFieldError]]:
    payload = default_file_storage_config().model_dump() if raw is None else raw
    try:
        config = _FILE_STORAGE_ADAPTER.validate_python(payload)
    except ValidationError as exc:
        return None, _file_storage_field_errors(exc, locale)
    provider = build_file_storage_provider(config)
    try:
        await provider.probe()
    except FileStorageError as exc:
        logger.warning("bootstrap_file_storage_probe_failed code=%s", exc.code)
        return None, [_file_storage_probe_error(exc.code, config.adapter_type, locale)]
    finally:
        await provider.aclose()
    return config, []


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


def _request_origin(request: Request) -> str:
    """Return the canonical origin the setup page was reached on."""
    host = request.headers.get("host")
    if not host:
        return DEFAULT_ORIGIN
    scheme = request.url.scheme
    if scheme == "https" and host.endswith(":443"):
        host = host[: -len(":443")]
    return f"{scheme}://{host}"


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
    logger.warning(
        "bootstrap_setup_required config_file=%s token=stdout",
        config_path.name,
    )

    app = create_app(origin=DEFAULT_ORIGIN)

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(
        request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        locale = _request_locale(request)
        return JSONResponse(
            {
                "code": "invalid_request",
                "message": translate_server_message("invalid_request", locale),
                "trace_id": str(getattr(request.state, "trace_id", "")),
            },
            status_code=422,
        )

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

    def require_setup_token(request: Request) -> None:
        locale = _request_locale(request)
        provided = request.headers.get("x-setup-token", "")
        now = time.monotonic()
        invalid_message = translate_server_message("setup_token_invalid", locale)
        expired_message = translate_server_message("setup_token_expired", locale)
        with token_lock:
            if consumed or token_hash is None:
                raise SetupError(401, "setup_token_invalid", invalid_message)
            if now >= expires_at:
                raise SetupError(401, "setup_token_expired", expired_message)
            if not verify_setup_token(provided, token_hash):
                raise SetupError(401, "setup_token_invalid", invalid_message)

    def claim_completion(locale: str) -> None:
        nonlocal in_flight
        with token_lock:
            if consumed:
                if config_path.exists():
                    raise SetupError(
                        409,
                        "setup_already_configured",
                        translate_server_message("setup_already_configured", locale),
                    )
                raise SetupError(
                    401,
                    "setup_token_invalid",
                    translate_server_message("setup_token_invalid", locale),
                )
            if in_flight:
                raise SetupError(
                    409,
                    "setup_in_progress",
                    translate_server_message("setup_in_progress", locale),
                )
            in_flight = True

    @app.get("/api/v1/setup/bootstrap/status")
    async def bootstrap_status(request: Request) -> BootstrapStatusResponse:
        locale = _request_locale(request)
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
                origin=_request_origin(request),
                timezone=DEFAULT_TIMEZONE,
                auth_mode="enforce",
                file_storage=default_file_storage_config(),
            ),
            token_expired=token_expired,
            token_guidance=(
                translate_server_message("bootstrap_token_guidance", locale)
                if token_expired
                else None
            ),
        )

    @app.post("/api/v1/setup/bootstrap/validate")
    async def validate_bootstrap(
        request: Request, body: BootstrapInput
    ) -> ServerValidationResponse:
        locale = _request_locale(request)
        require_setup_token(request)
        _bootstrap_locale(body.locale, locale)
        _, server_errors = await validate_server_connection(None, body, locale)
        _, storage_errors = await validate_file_storage(body.file_storage, locale)
        errors = [*server_errors, *storage_errors]
        return ServerValidationResponse(valid=not errors, errors=errors)

    @app.post("/api/v1/setup/bootstrap/complete")
    async def complete_bootstrap(
        request: Request, body: BootstrapInput
    ) -> BootstrapCompleteResponse:
        nonlocal consumed, in_flight, token_hash
        locale = _request_locale(request)
        if config_path.exists():
            raise SetupError(
                409,
                "setup_already_configured",
                translate_server_message("setup_already_configured", locale),
            )
        require_setup_token(request)
        claim_completion(locale)
        try:
            server_locale = _bootstrap_locale(body.locale, locale)
            server, server_errors = await validate_server_connection(None, body, locale)
            file_storage, storage_errors = await validate_file_storage(
                body.file_storage, locale
            )
            errors = [*server_errors, *storage_errors]
            if server is None or file_storage is None or errors:
                if server_errors:
                    code = "invalid_server_config"
                    message = translate_server_message("invalid_server_config", locale)
                else:
                    code = "invalid_file_storage_config"
                    message = translate_server_message(
                        "file_storage.invalid_config", locale
                    )
                raise SetupError(422, code, message, errors)
            server = server.model_copy(update={"locale": server_locale})
            install = InstallConfig(
                schema_version=INSTALL_SCHEMA_VERSION,
                server=server,
                providers=(),
                file_storage=file_storage,
            )
            try:
                write_install_config(config_path, install)
            except InstallConfigError:
                logger.error("bootstrap_config_invalid")
                raise SetupError(
                    500,
                    "install_config_invalid",
                    translate_server_message("install_config_invalid", locale),
                ) from None
            except OSError:
                logger.error("bootstrap_config_write_failed")
                raise SetupError(
                    500,
                    "install_config_write_failed",
                    translate_server_message("install_config_write_failed", locale),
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
