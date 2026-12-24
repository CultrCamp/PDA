"""Initial setup wizard API (ADR-026): server connection, providers, install YAML."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
)
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from pda_persistence.db import create_null_pool_engine
from pda_persistence.env_config import ServerEnvConfig, build_redis_client
from pda_persistence.install_config import (
    INSTALL_SCHEMA_VERSION,
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.providers import ProviderRepository, ProviderUnavailable
from pda_persistence.setup_state import (
    InMemorySetupStateStore,
    SetupStateStore,
    SetupStateUnavailable,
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


class ServerConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    timezone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
    ]
    postgres_dsn: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)
    ]
    redis_url: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048)] | None
    ) = None


class PostgresPrefill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int
    database: str
    username: str
    has_password: bool


class RedisPrefill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int
    database: int
    has_password: bool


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
    "postgres_dsn": (
        "invalid_postgres_dsn",
        "PostgreSQL 연결 문자열을 확인해 주세요.",
    ),
    "redis_url": ("invalid_redis_url", "Redis 연결 문자열을 확인해 주세요."),
}


def _field_errors(exc: ValidationError) -> list[SetupFieldError]:
    errors: list[SetupFieldError] = []
    seen: set[str] = set()
    for item in exc.errors():
        location = item.get("loc", ())
        field = str(location[0]) if location else ""
        if field in seen:
            continue
        seen.add(field)
        code, message = _FIELD_MESSAGES.get(
            field, ("invalid_server_config", "서버 연결 정보를 확인해 주세요.")
        )
        errors.append(SetupFieldError(field=field, code=code, message=message))
    return errors


def _build_server_config(
    server: ServerEnvConfig, body: ServerConnectionInput
) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            **server.model_dump(),
            "origin": body.origin.strip(),
            "timezone": body.timezone.strip(),
            "postgres_dsn": body.postgres_dsn.strip(),
            "redis_url": (body.redis_url or "").strip() or None,
            "redis_host": None,
            "redis_port": 6379,
            "redis_username": None,
            "redis_password": None,
            "redis_db": 0,
            "redis_key_prefix": "",
            "redis_channel_prefix": "",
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
    server: ServerEnvConfig, body: ServerConnectionInput
) -> tuple[ServerEnvConfig | None, list[SetupFieldError]]:
    try:
        candidate = _build_server_config(server, body)
    except ValidationError as exc:
        return None, _field_errors(exc)
    errors: list[SetupFieldError] = []
    if not await _postgres_reachable(candidate.postgres_dsn):
        errors.append(
            SetupFieldError(
                field="postgres_dsn",
                code="postgres_unreachable",
                message="PostgreSQL에 연결할 수 없습니다.",
            )
        )
    if (candidate.redis_url or candidate.redis_host) and not await _redis_reachable(
        candidate
    ):
        errors.append(
            SetupFieldError(
                field="redis_url",
                code="redis_unreachable",
                message="Redis에 연결할 수 없습니다.",
            )
        )
    return candidate, errors


async def _provider_ready(repo: ProviderRepository, owner_id: UUID) -> bool:
    items = await repo.list_providers(owner_id)
    return any(
        item.enabled and item.capability.last_test_status == "ok" for item in items
    )


async def _build_install_config(
    repo: ProviderRepository, owner_id: UUID, server: ServerEnvConfig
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
    )


def _file_valid(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        load_install_config(path)
    except InstallConfigError:
        return False
    return True


def _server_prefill(server: ServerEnvConfig) -> ServerPrefill:
    postgres = urlsplit(server.postgres_dsn)
    redis: RedisPrefill | None = None
    if server.redis_url:
        parsed = urlsplit(server.redis_url)
        redis = RedisPrefill(
            host=parsed.hostname or "",
            port=parsed.port or 6379,
            database=int(parsed.path.lstrip("/") or 0) if parsed.path else 0,
            has_password=bool(parsed.password),
        )
    elif server.redis_host:
        redis = RedisPrefill(
            host=server.redis_host,
            port=server.redis_port,
            database=server.redis_db,
            has_password=bool(server.redis_password),
        )
    return ServerPrefill(
        origin=server.origin,
        timezone=server.timezone,
        auth_mode=server.auth_mode,
        postgres=PostgresPrefill(
            host=postgres.hostname or "",
            port=postgres.port or 5432,
            database=postgres.path.lstrip("/"),
            username=postgres.username or "",
            has_password=bool(postgres.password),
        ),
        redis=redis,
    )


def install_setup(
    app: FastAPI,
    *,
    settings: SetupSettings,
    authorize: OwnerAuthorize | None = None,
    state: SetupStateStore | None = None,
) -> None:
    app.state.setup_settings = settings
    app.state.setup_state = state or InMemorySetupStateStore()

    def current_settings(request: Request) -> SetupSettings:
        value = getattr(request.app.state, "setup_settings", None)
        return value if isinstance(value, SetupSettings) else settings

    def current_state(request: Request) -> SetupStateStore:
        value = getattr(request.app.state, "setup_state", None)
        if value is None:
            raise SetupError(
                503,
                "storage_unavailable",
                "초기 설정 상태 저장소에 연결할 수 없습니다.",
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
                "Provider 저장소에 연결할 수 없습니다.",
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
                "초기 설정 상태 저장소에 연결할 수 없습니다.",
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
            server=_server_prefill(cfg.server),
        )

    @app.post("/api/v1/setup/server/validate")
    async def validate_server(
        request: Request, body: ServerConnectionInput, owner_id: Owner
    ) -> ServerValidationResponse:
        del owner_id
        cfg = current_settings(request)
        _, errors = await validate_server_connection(cfg.server, body)
        return ServerValidationResponse(valid=not errors, errors=errors)

    @app.post("/api/v1/setup/complete")
    async def complete_setup(
        request: Request, body: ServerConnectionInput, owner_id: Owner
    ) -> SetupCompleteResponse:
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
                "초기 설정 상태 저장소에 연결할 수 없습니다.",
            ) from None
        if already_completed:
            raise SetupError(
                409,
                "setup_already_completed",
                "초기 설정이 이미 완료되었습니다.",
            )
        server, errors = await validate_server_connection(cfg.server, body)
        if server is None or errors:
            raise SetupError(
                422,
                "invalid_server_config",
                "서버 연결 정보를 확인해 주세요.",
                errors,
            )
        repo = repository(request)
        try:
            if not await _provider_ready(repo, owner_id):
                raise SetupError(
                    422,
                    "provider_test_required",
                    "활성 Provider 중 하나 이상이 마지막 연결·모델 검사를 통과해야 합니다.",
                )
            install_config = await _build_install_config(repo, owner_id, server)
        except ProviderUnavailable:
            raise SetupError(
                503,
                "storage_unavailable",
                "Provider 저장소에 연결할 수 없습니다.",
            ) from None
        except ValidationError:
            logger.error("install_config_invalid code=provider_validation")
            raise SetupError(
                500,
                "install_config_invalid",
                "설치용 설정을 검증하지 못했습니다.",
            ) from None
        try:
            write_install_config(cfg.config_path, install_config)
        except InstallConfigError as exc:
            logger.error("install_config_invalid code=%s", exc.code)
            raise SetupError(
                500,
                "install_config_invalid",
                "설치용 설정을 검증하지 못했습니다.",
            ) from None
        except OSError:
            logger.error("install_config_write_failed")
            raise SetupError(
                500,
                "install_config_write_failed",
                "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다.",
            ) from None
        try:
            await state.mark_completed()
        except SetupStateUnavailable:
            logger.error("setup_state_write_failed")
            raise SetupError(
                503,
                "storage_unavailable",
                "초기 설정 상태를 저장할 수 없습니다.",
            ) from None
        logger.info("setup_completed schema_version=%s", INSTALL_SCHEMA_VERSION)
        return SetupCompleteResponse(schema_version=INSTALL_SCHEMA_VERSION)
