"""Server-wide IANA timezone settings API and service (ADR-033)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception
from pda_persistence.env_config import validate_timezone
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import InstallConfigError
from pda_persistence.server_timezone import (
    ServerTimezoneConflict,
    ServerTimezoneRecord,
    ServerTimezoneResolver,
    ServerTimezoneSnapshot,
    ServerTimezoneStore,
    ServerTimezoneUnavailable,
)

logger = logging.getLogger(__name__)

_INVALID_TIMEZONE_MESSAGE = "유효한 IANA 시간대를 입력해 주세요."
_STORAGE_UNAVAILABLE_MESSAGE = "서버 시간대 저장소에 연결할 수 없습니다."
_INSTALL_CONFIG_ERRORS: dict[str, tuple[int, str]] = {
    "config_missing": (503, "설치용 설정 파일을 찾을 수 없습니다."),
    "config_unreadable": (503, "설치용 설정 파일을 읽을 수 없습니다."),
    "config_corrupt": (500, "설치용 설정 파일 형식이 올바르지 않습니다."),
    "invalid_config": (500, "설치용 설정 값이 올바르지 않습니다."),
    "unsupported_schema_version": (
        500,
        "지원하지 않는 설치용 설정 스키마 버전입니다.",
    ),
}


class ServerTimezoneFieldError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    code: str
    message: str


class ServerTimezoneError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: list[ServerTimezoneFieldError] | None = None,
        *,
        message_key: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or []
        self.message_key = (
            message_key if message_key is not None else f"timezone.{code}"
        )


def _invalid_timezone_error() -> ServerTimezoneError:
    return ServerTimezoneError(
        422,
        "invalid_timezone",
        _INVALID_TIMEZONE_MESSAGE,
        fields=[
            ServerTimezoneFieldError(
                field="timezone",
                code="invalid_timezone",
                message=_INVALID_TIMEZONE_MESSAGE,
            )
        ],
    )


class ServerTimezoneView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str
    version: int


class ServerTimezoneUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timezone: str
    expected_version: int = Field(ge=0)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone_type(cls, value: object) -> object:
        if not isinstance(value, str):
            raise _invalid_timezone_error()
        return value


def _install_config_error(exc: InstallConfigError) -> ServerTimezoneError:
    status_code, message = _INSTALL_CONFIG_ERRORS.get(
        exc.code, (500, "설치용 설정을 처리할 수 없습니다.")
    )
    logger.error("server_timezone_install_config_error code=%s", exc.code)
    message_key = (
        f"timezone.{exc.code}"
        if exc.code in _INSTALL_CONFIG_ERRORS
        else "timezone.install_config_failed"
    )
    return ServerTimezoneError(
        status_code, exc.code, message, message_key=message_key
    )


class ServerTimezoneService:
    def __init__(
        self,
        store: ServerTimezoneStore,
        resolver: ServerTimezoneResolver,
        config_path: Path,
        *,
        on_changed: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._resolver = resolver
        self._config_path = config_path
        self._on_changed = on_changed
        self._lock = asyncio.Lock()

    def _apply_record(self, record: ServerTimezoneRecord) -> None:
        self._resolver.set_snapshot(
            ServerTimezoneSnapshot(
                timezone=record.timezone,
                version=record.version,
                zone=ZoneInfo(record.timezone),
            )
        )

    async def _notify_changed(self, timezone: str) -> None:
        if self._on_changed is None:
            return
        try:
            await self._on_changed(timezone)
        except Exception as exc:  # noqa: BLE001 - hook failure stays non-fatal.
            exception_class, reason = classify_exception(exc)
            logger.error(
                "server_timezone_change_hook_failed exception_class=%s reason=%s",
                exception_class,
                reason,
            )

    async def get_view(self) -> ServerTimezoneView:
        async with self._lock:
            try:
                snapshot = await self._resolver.resolve()
            except InstallConfigError as exc:
                raise _install_config_error(exc) from None
            except ServerTimezoneUnavailable:
                raise ServerTimezoneError(
                    503, "storage_unavailable", _STORAGE_UNAVAILABLE_MESSAGE
                ) from None
            return ServerTimezoneView(
                timezone=snapshot.timezone, version=snapshot.version
            )

    async def update(self, data: ServerTimezoneUpdateInput) -> ServerTimezoneView:
        async with self._lock:
            try:
                cleaned = validate_timezone(data.timezone)
            except ValueError:
                raise _invalid_timezone_error() from None
            try:
                record = await self._store.update_with_yaml(
                    cleaned,
                    expected_version=data.expected_version,
                    config_path=self._config_path,
                )
            except ServerTimezoneConflict:
                raise ServerTimezoneError(
                    409,
                    "server_timezone_conflict",
                    "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
                ) from None
            except InstallConfigError as exc:
                raise _install_config_error(exc) from None
            except OSError:
                raise ServerTimezoneError(
                    500,
                    "install_config_write_failed",
                    "설치용 설정 파일을 저장할 수 없습니다. 기존 파일은 변경하지 않았습니다.",
                ) from None
            except ServerTimezoneUnavailable:
                raise ServerTimezoneError(
                    503, "storage_unavailable", _STORAGE_UNAVAILABLE_MESSAGE
                ) from None
            self._apply_record(record)
            await self._notify_changed(record.timezone)
            logger.info(
                "server_timezone_updated timezone=%s version=%s",
                record.timezone,
                record.version,
            )
            return ServerTimezoneView(timezone=record.timezone, version=record.version)

    async def sync_after_setup_write(self, timezone: str) -> ServerTimezoneView:
        async with self._lock:
            try:
                record = await self._store.sync_from_yaml(timezone)
            except InstallConfigError as exc:
                raise _install_config_error(exc) from None
            except ValueError:
                raise ServerTimezoneError(
                    500,
                    "invalid_config",
                    "설치용 설정 값이 올바르지 않습니다.",
                ) from None
            except ServerTimezoneUnavailable:
                raise ServerTimezoneError(
                    503, "storage_unavailable", _STORAGE_UNAVAILABLE_MESSAGE
                ) from None
            self._apply_record(record)
            await self._notify_changed(record.timezone)
            return ServerTimezoneView(timezone=record.timezone, version=record.version)


def install_server_timezone(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    if getattr(app.state, "server_timezone_installed", False):
        return
    app.state.server_timezone_installed = True

    def service(request: Request) -> ServerTimezoneService:
        value = getattr(request.app.state, "server_timezone_service", None)
        if value is None:
            raise ServerTimezoneError(
                503, "storage_unavailable", _STORAGE_UNAVAILABLE_MESSAGE
            )
        return value

    @app.exception_handler(ServerTimezoneError)
    async def handle_timezone_error(
        request: Request, exc: ServerTimezoneError
    ) -> JSONResponse:
        locale = current_locale(request.app)
        message = translate_server_message(exc.message_key, locale)
        if message == exc.message_key:
            message = exc.message
        payload: dict[str, object] = {
            "code": exc.code,
            "message": message,
            "trace_id": str(getattr(request.state, "trace_id", "")),
        }
        if exc.fields:
            fields: list[dict[str, str]] = []
            for item in exc.fields:
                data = item.model_dump()
                key = f"timezone.{item.code}"
                translated = translate_server_message(key, locale)
                if translated != key:
                    data["message"] = translated
                fields.append(data)
            payload["fields"] = fields
        return JSONResponse(payload, status_code=exc.status_code)

    Owner = Annotated[UUID, Depends(authorize)]

    @app.get("/api/v1/settings/timezone")
    async def get_server_timezone(
        request: Request, owner_id: Owner
    ) -> ServerTimezoneView:
        del owner_id
        return await service(request).get_view()

    @app.put("/api/v1/settings/timezone")
    async def update_server_timezone(
        request: Request,
        body: ServerTimezoneUpdateInput,
        owner_id: Owner,
    ) -> ServerTimezoneView:
        del owner_id
        return await service(request).update(body)
