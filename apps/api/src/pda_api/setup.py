"""Initial setup wizard API (ADR-026): server connection, providers, install YAML."""

import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from pda_api.integrations import seed_bundled_integrations
from pda_api.server_locale import (
    ServerLocaleError,
    ServerLocaleService,
    current_locale,
)
from pda_api.server_timezone import (
    ServerTimezoneError,
    ServerTimezoneService,
    ServerTimezoneView,
)
from pda_file_storage import FileStorageConfig, default_file_storage_config
from pda_logging.redaction import classify_exception
from pda_persistence.db import create_null_pool_engine
from pda_persistence.env_config import (
    DEFAULT_LOCALE,
    ServerEnvConfig,
    build_redis_client,
)
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import (
    INSTALL_SCHEMA_VERSION,
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    dump_yaml_mapping,
    load_install_config,
    parse_yaml_mapping,
    render_install_yaml,
    write_install_config,
)
from pda_persistence.providers import (
    ProviderNotFound,
    ProviderRepository,
    ProviderUnavailable,
)
from pda_persistence.server_locale import (
    ServerLocaleResolver,
    ServerLocaleUnavailable,
)
from pda_persistence.server_timezone import (
    ServerTimezoneResolver,
    ServerTimezoneUnavailable,
)
from pda_persistence.setup_state import (
    InMemorySetupStateStore,
    SetupStateStore,
    SetupStateUnavailable,
)
from pda_security.audit_bridge import (
    ConfigAuditBridge,
    diff_config_field_names,
    emit_audit_write_failed,
    normalize_trace_id,
)

logger = logging.getLogger(__name__)

type OwnerAuthorize = Callable[[Request], Awaitable[UUID]]


class SetupError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: list[SetupFieldError] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or []


class SetupFieldError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    code: str
    message: str


class PostgresConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    port: int = 5432
    database: str
    username: str
    password: str | None = None
    sslmode: str | None = None


class RedisConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    port: int = 6379
    database: int = 0
    username: str | None = None
    password: str | None = None
    tls: bool = False


class ServerConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: str
    timezone: str
    postgres: PostgresConnectionInput
    redis: RedisConnectionInput | None = None


class PostgresPrefill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int
    database: str
    username: str
    has_password: bool
    sslmode: str | None


class RedisPrefill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int
    database: int
    username: str | None
    has_password: bool
    tls: bool


class ServerPrefill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str
    timezone: str
    auth_mode: Literal["enforce", "disabled"]
    postgres: PostgresPrefill
    redis: RedisPrefill | None


class SetupStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: bool
    schema_version: int
    config_file: str
    config_error: str | None
    provider_ready: bool
    server: ServerPrefill


class ServerValidationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool
    errors: list[SetupFieldError]


class SetupCompleteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: Literal[True] = True
    schema_version: int


@dataclass(frozen=True, slots=True)
class SetupSettings:
    config_path: Path
    server: ServerEnvConfig


_FIELD_MESSAGES = {
    "origin": ("invalid_origin", "HTTPS로 시작하는 정식 서버 주소를 입력해 주세요."),
    "timezone": ("invalid_timezone", "유효한 IANA 시간대를 입력해 주세요."),
    "postgres": ("invalid_postgres_config", "PostgreSQL 연결 정보를 확인해 주세요."),
    "postgres.host": ("invalid_postgres_host", "PostgreSQL 호스트를 확인해 주세요."),
    "postgres.port": ("invalid_postgres_port", "PostgreSQL 포트를 확인해 주세요."),
    "postgres.database": (
        "invalid_postgres_database",
        "PostgreSQL 데이터베이스 이름을 확인해 주세요.",
    ),
    "postgres.username": (
        "invalid_postgres_username",
        "PostgreSQL 사용자 이름을 확인해 주세요.",
    ),
    "postgres.password": (
        "invalid_postgres_password",
        "PostgreSQL 비밀번호를 확인해 주세요.",
    ),
    "postgres.sslmode": (
        "invalid_postgres_sslmode",
        "PostgreSQL SSL 모드를 확인해 주세요.",
    ),
    "redis": ("invalid_redis_config", "Redis 연결 정보를 확인해 주세요."),
    "redis.host": ("invalid_redis_host", "Redis 호스트를 확인해 주세요."),
    "redis.port": ("invalid_redis_port", "Redis 포트를 확인해 주세요."),
    "redis.database": ("invalid_redis_database", "Redis DB 번호를 확인해 주세요."),
    "redis.username": ("invalid_redis_username", "Redis 사용자 이름을 확인해 주세요."),
    "redis.password": ("invalid_redis_password", "Redis 비밀번호를 확인해 주세요."),
    "redis.tls": ("invalid_redis_tls", "Redis TLS 설정을 확인해 주세요."),
}


_FIELD_ALIASES = {
    "postgres_host": "postgres.host",
    "postgres_port": "postgres.port",
    "postgres_database": "postgres.database",
    "postgres_username": "postgres.username",
    "postgres_password": "postgres.password",
    "postgres_sslmode": "postgres.sslmode",
    "redis_host": "redis.host",
    "redis_port": "redis.port",
    "redis_db": "redis.database",
    "redis_username": "redis.username",
    "redis_password": "redis.password",
    "redis_tls": "redis.tls",
}


def _field_errors(
    exc: ValidationError, locale: str = DEFAULT_LOCALE
) -> list[SetupFieldError]:
    errors: list[SetupFieldError] = []
    seen: set[str] = set()
    for item in exc.errors():
        location = item.get("loc", ())
        raw_field = ".".join(str(part) for part in location)
        field = _FIELD_ALIASES.get(raw_field, raw_field)
        if field in seen:
            continue
        seen.add(field)
        code, default_message = _FIELD_MESSAGES.get(
            field, ("invalid_server_config", "서버 연결 정보를 확인해 주세요.")
        )
        message = translate_server_message(code, locale)
        if message == code:
            message = default_message
        errors.append(SetupFieldError(field=field, code=code, message=message))
    return errors


def _build_server_config(
    server: ServerEnvConfig | None, body: ServerConnectionInput
) -> ServerEnvConfig:
    base = server.model_dump() if server is not None else {}
    if server is not None and "notifications" in ServerEnvConfig.model_fields:
        # model_dump omits write-only notification secrets; keep the model as-is.
        base["notifications"] = getattr(server, "notifications", None)
    postgres = body.postgres
    postgres_password = (
        postgres.password
        if postgres.password is not None
        else base.get("postgres_password")
    )
    redis = body.redis
    if redis is None:
        redis_data: dict[str, object] = {
            "redis_host": None,
            "redis_port": 6379,
            "redis_username": None,
            "redis_password": None,
            "redis_db": 0,
            "redis_tls": False,
        }
    else:
        redis_password = (
            redis.password if redis.password is not None else base.get("redis_password")
        )
        redis_data = {
            "redis_host": redis.host.strip(),
            "redis_port": redis.port,
            "redis_username": (redis.username or "").strip() or None,
            "redis_password": redis_password or None,
            "redis_db": redis.database,
            "redis_tls": redis.tls,
        }
    return ServerEnvConfig.model_validate(
        {
            **base,
            "origin": body.origin.strip(),
            "timezone": body.timezone.strip(),
            "postgres_host": postgres.host.strip(),
            "postgres_port": postgres.port,
            "postgres_database": postgres.database.strip(),
            "postgres_username": postgres.username.strip(),
            "postgres_password": postgres_password or None,
            "postgres_sslmode": postgres.sslmode,
            **redis_data,
        }
    )


async def _postgres_reachable(dsn: str) -> bool:
    try:
        engine = create_null_pool_engine(dsn, timeout=3.0, command_timeout=5.0)
    except ValueError:
        return False
    try:
        async with engine.connect() as connection:
            await connection.execute(select(1))
        return True
    except SQLAlchemyError, OSError, TimeoutError, ValueError:
        return False
    finally:
        await engine.dispose()


async def _redis_reachable(server: ServerEnvConfig) -> bool:
    client = build_redis_client(server)
    if client is None:
        return True
    try:
        return bool(await client.ping())
    except RedisError, OSError, TimeoutError:
        return False
    finally:
        await client.aclose()


async def validate_server_connection(
    server: ServerEnvConfig | None,
    body: ServerConnectionInput,
    locale: str = DEFAULT_LOCALE,
) -> tuple[ServerEnvConfig | None, list[SetupFieldError]]:
    try:
        candidate = _build_server_config(server, body)
    except ValidationError as exc:
        return None, _field_errors(exc, locale)
    errors: list[SetupFieldError] = []
    if not await _postgres_reachable(candidate.postgres_dsn):
        errors.append(
            SetupFieldError(
                field="postgres",
                code="postgres_unreachable",
                message=translate_server_message("postgres_unreachable", locale),
            )
        )
    if candidate.redis_host and not await _redis_reachable(candidate):
        errors.append(
            SetupFieldError(
                field="redis",
                code="redis_unreachable",
                message=translate_server_message("redis_unreachable", locale),
            )
        )
    return candidate, errors


async def _provider_ready(repo: ProviderRepository, owner_id: UUID) -> bool:
    items = await repo.list_providers(owner_id)
    return any(
        item.enabled and item.capability.last_test_status == "ok" for item in items
    )


async def _build_install_config(
    repo: ProviderRepository,
    owner_id: UUID,
    server: ServerEnvConfig,
    file_storage: FileStorageConfig,
) -> InstallConfig:
    items = await repo.list_providers(owner_id)
    providers: list[InstallProviderConfig] = []
    for item in items:
        secret = await repo.read_secret(owner_id, item.id)
        providers.append(
            InstallProviderConfig(
                provider_key=item.provider_key,
                adapter_type=item.adapter_type,
                endpoint=item.endpoint,
                capabilities=item.capabilities,
                capability_models=item.capability_models,
                capability_settings=item.capability.settings,
                api_key=secret,
                timeout_seconds=item.timeout_seconds,
                is_default=item.is_default,
                enabled=item.enabled,
                allow_fallback=item.allow_fallback,
                fallback_order=item.fallback_order,
                speech_options=item.speech_options,
                queue=item.queue,
                usage_policy=item.usage_policy,
                decision_options=item.decision_options,
            )
        )
    return InstallConfig(
        schema_version=INSTALL_SCHEMA_VERSION,
        server=server,
        providers=tuple(providers),
        file_storage=file_storage,
    )


def _file_valid(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        load_install_config(path)
    except InstallConfigError:
        return False
    return True


def _notifications_block_from_server(server: ServerEnvConfig) -> object | None:
    notifications = getattr(server, "notifications", None)
    if notifications is None:
        return None
    if isinstance(notifications, dict):
        return notifications
    data = notifications.model_dump(mode="json", exclude_none=True)
    if not isinstance(data, dict):
        return None
    for kind, secret_name in (
        ("smtp", "password"),
        ("webhook", "secret"),
        ("mqtt", "password"),
    ):
        seed = getattr(notifications, kind, None)
        if seed is None:
            continue
        secret = getattr(seed, secret_name, None)
        if secret:
            section = data.setdefault(kind, {})
            if isinstance(section, dict):
                section[secret_name] = secret
    return data


def _read_notifications_block(path: Path) -> tuple[str, object] | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    raw = parse_yaml_mapping(text)
    if raw is None:
        return None
    if raw.get("notifications") is not None:
        return "top", raw["notifications"]
    server = raw.get("server")
    if isinstance(server, dict) and server.get("notifications") is not None:
        return "server", server["notifications"]
    return None


def _atomic_write_install_payload(path: Path, payload: str) -> None:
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
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def _restore_raw_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def _merge_notifications_block(
    data: dict[str, Any], location: str, block: object
) -> None:
    if location == "top":
        data["notifications"] = block
        return
    server = data.get("server")
    if not isinstance(server, dict):
        raise InstallConfigError("invalid_config", "설정 파일 검증에 실패했습니다.")
    server["notifications"] = block


def _write_install_config_preserving_notifications(
    path: Path,
    config: InstallConfig,
    preserved: tuple[str, object] | None,
) -> None:
    if preserved is None:
        write_install_config(path, config)
        return
    location, block = preserved
    supported = (
        "notifications" in InstallConfig.model_fields
        if location == "top"
        else "notifications" in ServerEnvConfig.model_fields
    )
    if not supported:
        write_install_config(path, config)
        return
    try:
        data = parse_yaml_mapping(render_install_yaml(config))
        if data is None:
            raise InstallConfigError("invalid_config", "설정 파일 검증에 실패했습니다.")
        _merge_notifications_block(data, location, block)
        InstallConfig.model_validate(data)
        payload = dump_yaml_mapping(data)
    except ValidationError:
        raise InstallConfigError(
            "invalid_config", "설정 파일 검증에 실패했습니다."
        ) from None
    _atomic_write_install_payload(path, payload)


async def backfill_setup_completion(
    *,
    config_path: Path,
    server: ServerEnvConfig,
    state: SetupStateStore,
    repository: ProviderRepository,
    owner_id: UUID | None,
    timezone_service: ServerTimezoneService | None = None,
    locale_service: ServerLocaleService | None = None,
) -> bool:
    """Complete setup for an existing installation created before the state marker."""
    if owner_id is None:
        return False
    try:
        existing = load_install_config(config_path)
    except InstallConfigError:
        return False
    try:
        if await state.is_completed():
            return False
        if not await _provider_ready(repository, owner_id):
            return False
        install_config = await _build_install_config(
            repository, owner_id, server, existing.file_storage
        )
        preserved = _read_notifications_block(config_path)
        if preserved is None:
            block = _notifications_block_from_server(server)
            if block is not None:
                preserved = ("server", block)
        _write_install_config_preserving_notifications(
            config_path, install_config, preserved
        )
        if timezone_service is not None:
            await timezone_service.sync_after_setup_write(
                install_config.server.timezone
            )
        if locale_service is not None:
            await locale_service.sync_after_setup_write(
                install_config.server.locale
            )
        await state.mark_completed()
    except (
        InstallConfigError,
        InvalidTag,
        KeyError,
        OSError,
        ProviderNotFound,
        ProviderUnavailable,
        ServerLocaleError,
        ServerLocaleUnavailable,
        ServerTimezoneError,
        ServerTimezoneUnavailable,
        SetupStateUnavailable,
        ValidationError,
    ) as exc:
        logger.warning(
            "setup_completion_backfill_failed code=%s",
            getattr(exc, "code", type(exc).__name__),
        )
        return False
    logger.info("setup_completion_backfilled")
    return True


def _effective_timezone(request: Request, fallback: str) -> str:
    resolver = getattr(request.app.state, "server_timezone_resolver", None)
    if isinstance(resolver, ServerTimezoneResolver) and resolver.initialized:
        return resolver.timezone_name
    return fallback


def _server_with_effective_timezone(
    request: Request, server: ServerEnvConfig
) -> ServerEnvConfig:
    return server.model_copy(
        update={"timezone": _effective_timezone(request, server.timezone)}
    )


def _effective_locale(request: Request, fallback: str) -> str:
    resolver = getattr(request.app.state, "server_locale_resolver", None)
    if isinstance(resolver, ServerLocaleResolver) and resolver.initialized:
        return resolver.locale
    settings = getattr(request.app.state, "setup_settings", None)
    if isinstance(settings, SetupSettings) and settings.config_path.is_file():
        try:
            return load_install_config(settings.config_path).server.locale
        except InstallConfigError:
            pass
    return fallback


def _request_locale(request: Request) -> str:
    return current_locale(request.app)


def _server_with_effective_locale(
    request: Request, server: ServerEnvConfig
) -> ServerEnvConfig:
    return server.model_copy(
        update={"locale": _effective_locale(request, server.locale)}
    )


def _server_prefill(server: ServerEnvConfig) -> ServerPrefill:
    # Notification channel settings and their write-only secrets are never prefill.
    redis: RedisPrefill | None = None
    if server.redis_host:
        redis = RedisPrefill(
            host=server.redis_host,
            port=server.redis_port,
            database=server.redis_db,
            username=server.redis_username,
            has_password=bool(server.redis_password),
            tls=server.redis_tls,
        )
    return ServerPrefill(
        origin=server.origin,
        timezone=server.timezone,
        auth_mode=server.auth_mode,
        postgres=PostgresPrefill(
            host=server.postgres_host,
            port=server.postgres_port,
            database=server.postgres_database,
            username=server.postgres_username,
            has_password=bool(server.postgres_password),
            sslmode=server.postgres_sslmode,
        ),
        redis=redis,
    )


def install_setup(
    app: FastAPI,
    *,
    settings: SetupSettings,
    authorize: OwnerAuthorize | None = None,
    state: SetupStateStore | None = None,
    audit_bridge: ConfigAuditBridge | None = None,
) -> None:
    app.state.setup_settings = settings
    app.state.setup_state = state or InMemorySetupStateStore()
    config_audit = audit_bridge if audit_bridge is not None else ConfigAuditBridge()

    def current_settings(request: Request) -> SetupSettings:
        value = getattr(request.app.state, "setup_settings", None)
        return value if isinstance(value, SetupSettings) else settings

    def current_state(request: Request) -> SetupStateStore:
        value = getattr(request.app.state, "setup_state", None)
        if value is None:
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message(
                    "setup_state_storage_unavailable", _request_locale(request)
                ),
            )
        return value

    async def owner(request: Request) -> UUID:
        if authorize is not None:
            return await authorize(request)
        auth = getattr(app.state, "auth", None)
        if auth is None:
            from starlette.exceptions import HTTPException

            raise HTTPException(401)
        return await auth.authorize(request)

    def repository(request: Request) -> ProviderRepository:
        repo = getattr(request.app.state, "providers_store", None)
        if repo is None:
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message(
                    "provider_storage_unavailable", _request_locale(request)
                ),
            )
        return repo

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

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/api/v1/setup/status")
    async def setup_status(request: Request, owner_id: Owner) -> SetupStatusResponse:
        cfg = current_settings(request)
        file_valid = False
        config_error: str | None = None
        if cfg.config_path.exists():
            try:
                load_install_config(cfg.config_path)
                file_valid = True
            except InstallConfigError as exc:
                config_error = exc.code
        try:
            state_completed = await current_state(request).is_completed()
        except SetupStateUnavailable:
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message(
                    "setup_state_storage_unavailable", _request_locale(request)
                ),
            ) from None
        try:
            ready = await _provider_ready(repository(request), owner_id)
        except ProviderUnavailable, SetupError:
            ready = False
        return SetupStatusResponse(
            completed=state_completed and file_valid,
            schema_version=INSTALL_SCHEMA_VERSION,
            config_file=cfg.config_path.name,
            config_error=config_error,
            provider_ready=ready,
            server=_server_prefill(
                _server_with_effective_locale(
                    request, _server_with_effective_timezone(request, cfg.server)
                )
            ),
        )

    @app.post("/api/v1/setup/server/validate")
    async def validate_server(
        request: Request, body: ServerConnectionInput, owner_id: Owner
    ) -> ServerValidationResponse:
        del owner_id
        cfg = current_settings(request)
        _, errors = await validate_server_connection(
            cfg.server, body, _request_locale(request)
        )
        return ServerValidationResponse(valid=not errors, errors=errors)

    @app.post("/api/v1/setup/complete")
    async def complete_setup(
        request: Request, owner_id: Owner, body: ServerConnectionInput | None = None
    ) -> SetupCompleteResponse:
        locale = _request_locale(request)
        cfg = current_settings(request)
        state = current_state(request)
        try:
            already_completed = await state.is_completed() and _file_valid(
                cfg.config_path
            )
        except SetupStateUnavailable:
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message("setup_state_storage_unavailable", locale),
            ) from None
        if already_completed:
            raise SetupError(
                409,
                "setup_already_completed",
                translate_server_message("setup_already_completed", locale),
            )
        if body is None:
            server = _server_with_effective_timezone(request, cfg.server)
        else:
            server, errors = await validate_server_connection(cfg.server, body, locale)
            if server is None or errors:
                raise SetupError(
                    422,
                    "invalid_server_config",
                    translate_server_message("invalid_server_config", locale),
                    errors,
                )
        server = _server_with_effective_locale(request, server)
        had_config_file = cfg.config_path.exists()
        previous_config: InstallConfig | None = None
        previous_raw_bytes: bytes | None = None
        if had_config_file:
            try:
                previous_config = load_install_config(cfg.config_path)
            except InstallConfigError:
                previous_config = None
                try:
                    previous_raw_bytes = cfg.config_path.read_bytes()
                except OSError:
                    previous_raw_bytes = None
        file_storage = (
            previous_config.file_storage
            if previous_config is not None
            else default_file_storage_config()
        )
        repo = repository(request)
        try:
            if not await _provider_ready(repo, owner_id):
                raise SetupError(
                    422,
                    "provider_test_required",
                    translate_server_message("provider_test_required", locale),
                )
            install_config = await _build_install_config(
                repo, owner_id, server, file_storage
            )
        except ProviderUnavailable:
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message("provider_storage_unavailable", locale),
            ) from None
        except ValidationError:
            logger.error("install_config_invalid code=provider_validation")
            raise SetupError(
                500,
                "install_config_invalid",
                translate_server_message("install_config_invalid", locale),
            ) from None
        preserved = _read_notifications_block(cfg.config_path)
        if preserved is None:
            block = _notifications_block_from_server(server)
            if block is not None:
                preserved = ("server", block)
        changed_fields = diff_config_field_names(
            previous_config.model_dump(mode="json")
            if previous_config is not None
            else None,
            install_config.model_dump(mode="json"),
        )
        previous_version = (
            str(previous_config.schema_version)
            if previous_config is not None
            else None
        )
        new_version = str(install_config.schema_version)

        def record_config_audit(outcome: str, reason: str | None = None) -> None:
            # Field names and versions only: secret values are never passed.
            try:
                config_audit.record_change(
                    action="setup_complete",
                    actor_scope=f"owner:{owner_id}",
                    object_ref="config:install",
                    changed_fields=changed_fields,
                    previous_version=previous_version,
                    new_version=new_version,
                    outcome=outcome,
                    reason=reason,
                    trace_id=normalize_trace_id(
                        getattr(request.state, "trace_id", None)
                    ),
                    request_id=normalize_trace_id(
                        getattr(request.state, "request_id", None)
                    ),
                )
            except Exception:  # noqa: BLE001 - audit failure must not break setup
                emit_audit_write_failed(
                    domain="config", action="setup_complete", denied=False
                )

        def restore_previous_config(event_prefix: str) -> None:
            if previous_config is not None:
                try:
                    _write_install_config_preserving_notifications(
                        cfg.config_path, previous_config, preserved
                    )
                except (InstallConfigError, OSError) as restore_exc:
                    exception_class, reason = classify_exception(restore_exc)
                    logger.error(
                        "%s_yaml_restore_failed exception_class=%s reason=%s",
                        event_prefix,
                        exception_class,
                        reason,
                    )
            elif previous_raw_bytes is not None:
                try:
                    _restore_raw_bytes(cfg.config_path, previous_raw_bytes)
                except OSError as restore_exc:
                    exception_class, reason = classify_exception(restore_exc)
                    logger.error(
                        "%s_yaml_restore_failed exception_class=%s reason=%s",
                        event_prefix,
                        exception_class,
                        reason,
                    )
            elif not had_config_file:
                try:
                    cfg.config_path.unlink(missing_ok=True)
                except OSError as remove_exc:
                    exception_class, reason = classify_exception(remove_exc)
                    logger.error(
                        "%s_yaml_remove_failed exception_class=%s reason=%s",
                        event_prefix,
                        exception_class,
                        reason,
                    )

        try:
            _write_install_config_preserving_notifications(
                cfg.config_path, install_config, preserved
            )
        except InstallConfigError as exc:
            record_config_audit("failed", reason=exc.code)
            logger.error("install_config_invalid code=%s", exc.code)
            raise SetupError(
                500,
                "install_config_invalid",
                translate_server_message("install_config_invalid", locale),
            ) from None
        except OSError:
            record_config_audit("failed", reason="io_error")
            logger.error("install_config_write_failed")
            raise SetupError(
                500,
                "install_config_write_failed",
                translate_server_message("install_config_write_failed", locale),
            ) from None
        synced_timezone: ServerTimezoneView | None = None
        timezone_service = getattr(request.app.state, "server_timezone_service", None)
        if timezone_service is not None:
            try:
                synced_timezone = await timezone_service.sync_after_setup_write(
                    server.timezone
                )
            except ServerTimezoneError as exc:
                restore_previous_config("setup_timezone")
                logger.error(
                    "setup_timezone_sync_failed code=%s",
                    getattr(exc, "code", type(exc).__name__),
                )
                record_config_audit("failed", reason="unavailable")
                raise SetupError(
                    503,
                    "storage_unavailable",
                    translate_server_message("timezone_storage_unavailable", locale),
                ) from None
        locale_service = getattr(request.app.state, "server_locale_service", None)
        if locale_service is not None:
            try:
                await locale_service.sync_after_setup_write(server.locale)
            except ServerLocaleError as exc:
                restore_previous_config("setup_locale")
                logger.error(
                    "setup_locale_sync_failed code=%s",
                    getattr(exc, "code", type(exc).__name__),
                )
                record_config_audit("failed", reason="unavailable")
                raise SetupError(
                    503,
                    "storage_unavailable",
                    translate_server_message("server_locale_unavailable", locale),
                ) from None
        try:
            await state.mark_completed()
        except SetupStateUnavailable:
            record_config_audit("failed", reason="unavailable")
            logger.error("setup_state_write_failed")
            raise SetupError(
                503,
                "storage_unavailable",
                translate_server_message("setup_state_write_failed", locale),
            ) from None
        record_config_audit("ok")
        manager = getattr(request.app.state, "mcp_manager", None)
        bundled_command = getattr(request.app.state, "bundled_mcp_command", None)
        if manager is not None:
            effective_timezone = (
                synced_timezone.timezone
                if synced_timezone is not None
                else _effective_timezone(request, server.timezone)
            )
            await seed_bundled_integrations(
                manager,
                owner_id,
                command=bundled_command,
                schedule_data_dir=server.mcp_schedule_data_dir,
                timezone=effective_timezone,
            )
        logger.info("setup_completed schema_version=%s", INSTALL_SCHEMA_VERSION)
        return SetupCompleteResponse(schema_version=INSTALL_SCHEMA_VERSION)
