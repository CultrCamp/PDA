"""Server-wide UI locale settings API and service (ADR-034)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_logging.redaction import classify_exception
from pda_persistence.env_config import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    validate_locale,
)
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import InstallConfigError
from pda_persistence.server_locale import (
    ServerLocaleConflict,
    ServerLocaleRecord,
    ServerLocaleResolver,
    ServerLocaleSnapshot,
    ServerLocaleStore,
    ServerLocaleUnavailable,
)

logger = logging.getLogger(__name__)

_INSTALL_CONFIG_ERRORS: dict[str, tuple[int, str]] = {
    "config_missing": (503, "server_locale_yaml_missing"),
    "config_unreadable": (503, "server_locale_yaml_invalid"),
    "config_corrupt": (500, "server_locale_yaml_invalid"),
    "invalid_config": (500, "server_locale_yaml_invalid"),
    "unsupported_schema_version": (500, "unsupported_schema_version"),
}


class ServerLocaleFieldError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    code: str
    message: str


class ServerLocaleError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: list[ServerLocaleFieldError] | None = None,
        *,
        message_key: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or []
        self.message_key = message_key if message_key is not None else code


def _invalid_locale_error(locale: str = DEFAULT_LOCALE) -> ServerLocaleError:
    message = translate_server_message("invalid_locale", locale)
    return ServerLocaleError(
        422,
        "invalid_locale",
        message,
        fields=[
            ServerLocaleFieldError(
                field="locale",
                code="invalid_locale",
                message=message,
            )
        ],
        message_key="invalid_locale",
    )


class ServerLocaleView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: str
    version: int


class ServerLocaleState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: str | None
    version: int | None
    supported: list[str]


class ServerLocaleUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    locale: str
    expected_version: int = Field(ge=0)

    @field_validator("locale", mode="before")
    @classmethod
    def _validate_locale_type(cls, value: object) -> object:
        if not isinstance(value, str):
            raise _invalid_locale_error()
        return value


def current_locale(app: FastAPI) -> str:
    """Return the active server locale for API messages and metadata."""
    helper = getattr(app.state, "current_locale", None)
    if callable(helper):
        value = helper()
        if isinstance(value, str) and value in SUPPORTED_LOCALES:
            return value
    resolver = getattr(app.state, "server_locale_resolver", None)
    if isinstance(resolver, ServerLocaleResolver) and resolver.initialized:
        return resolver.locale
    return DEFAULT_LOCALE


class ServerLocaleService:
    def __init__(
        self,
        store: ServerLocaleStore,
        resolver: ServerLocaleResolver,
        config_path: Path,
        *,
        on_changed: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._resolver = resolver
        self._config_path = config_path
        self._on_changed = on_changed
        self._lock = asyncio.Lock()

    def _active_locale(self) -> str:
        if self._resolver.initialized:
            return self._resolver.locale
        return DEFAULT_LOCALE

    def _error(self, status_code: int, key: str) -> ServerLocaleError:
        message = translate_server_message(key, self._active_locale())
        return ServerLocaleError(
            status_code,
            key,
            message,
            message_key=key,
        )

    def _install_config_error(self, exc: InstallConfigError) -> ServerLocaleError:
        status_code, key = _INSTALL_CONFIG_ERRORS.get(
            exc.code, (500, "server_locale_yaml_invalid")
        )
        logger.error("server_locale_install_config_error code=%s", exc.code)
        return self._error(status_code, key)

    def _apply_record(self, record: ServerLocaleRecord) -> None:
        self._resolver.set_snapshot(
            ServerLocaleSnapshot(locale=record.locale, version=record.version)
        )

    async def _notify_changed(self, locale: str) -> None:
        if self._on_changed is None:
            return
        try:
            await self._on_changed(locale)
        except Exception as exc:  # noqa: BLE001 - hook failure stays non-fatal.
            exception_class, reason = classify_exception(exc)
            logger.error(
                "server_locale_change_hook_failed exception_class=%s reason=%s",
                exception_class,
                reason,
            )

    async def get_locale(self) -> ServerLocaleState:
        async with self._lock:
            if not self._config_path.is_file() or not self._resolver.initialized:
                return ServerLocaleState(
                    locale=None,
                    version=None,
                    supported=list(SUPPORTED_LOCALES),
                )
            try:
                snapshot = await self._resolver.resolve()
            except InstallConfigError as exc:
                raise self._install_config_error(exc) from None
            except ServerLocaleUnavailable:
                raise self._error(503, "server_locale_unavailable") from None
            return ServerLocaleState(
                locale=snapshot.locale,
                version=snapshot.version,
                supported=list(SUPPORTED_LOCALES),
            )

    async def update_locale(
        self, locale: str, expected_version: int
    ) -> ServerLocaleView:
        async with self._lock:
            current = self._active_locale()
            if not isinstance(locale, str):
                raise _invalid_locale_error(current)
            try:
                cleaned = validate_locale(locale)
            except ValueError:
                raise _invalid_locale_error(current) from None
            try:
                record = await self._store.update_with_yaml(
                    cleaned,
                    expected_version=expected_version,
                    config_path=self._config_path,
                )
            except ServerLocaleConflict:
                raise self._error(409, "server_locale_conflict") from None
            except InstallConfigError as exc:
                raise self._install_config_error(exc) from None
            except OSError:
                raise self._error(500, "server_locale_write_failed") from None
            except ServerLocaleUnavailable:
                raise self._error(503, "server_locale_unavailable") from None
            self._apply_record(record)
            await self._notify_changed(record.locale)
            logger.info(
                "server_locale_updated locale=%s version=%s",
                record.locale,
                record.version,
            )
            return ServerLocaleView(locale=record.locale, version=record.version)

    async def sync_after_setup_write(self, locale: str) -> ServerLocaleView:
        async with self._lock:
            try:
                record = await self._store.sync_from_yaml(locale)
            except InstallConfigError as exc:
                raise self._install_config_error(exc) from None
            except ValueError:
                raise self._error(500, "server_locale_invalid_payload") from None
            except ServerLocaleUnavailable:
                raise self._error(503, "server_locale_unavailable") from None
            self._apply_record(record)
            await self._notify_changed(record.locale)
            return ServerLocaleView(locale=record.locale, version=record.version)


def install_server_locale(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    if getattr(app.state, "server_locale_installed", False):
        return
    app.state.server_locale_installed = True
    if not callable(getattr(app.state, "current_locale", None)):

        def active_locale() -> str:
            resolver = getattr(app.state, "server_locale_resolver", None)
            if isinstance(resolver, ServerLocaleResolver) and resolver.initialized:
                return resolver.locale
            return DEFAULT_LOCALE

        app.state.current_locale = active_locale

    def service(request: Request) -> ServerLocaleService:
        value = getattr(request.app.state, "server_locale_service", None)
        if value is None:
            raise ServerLocaleError(
                503,
                "server_locale_unavailable",
                translate_server_message(
                    "server_locale_unavailable", current_locale(request.app)
                ),
                message_key="server_locale_unavailable",
            )
        return value

    @app.exception_handler(ServerLocaleError)
    async def handle_locale_error(
        request: Request, exc: ServerLocaleError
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
                translated = translate_server_message(item.code, locale)
                if translated != item.code:
                    data["message"] = translated
                fields.append(data)
            payload["fields"] = fields
        return JSONResponse(payload, status_code=exc.status_code)

    Owner = Annotated[UUID, Depends(authorize)]

    @app.get("/api/v1/settings/locale")
    async def get_server_locale(
        request: Request, response: Response
    ) -> ServerLocaleState:
        response.headers["Cache-Control"] = "no-store"
        value = getattr(request.app.state, "server_locale_service", None)
        if value is None:
            return ServerLocaleState(
                locale=None,
                version=None,
                supported=list(SUPPORTED_LOCALES),
            )
        return await value.get_locale()

    @app.put("/api/v1/settings/locale")
    async def update_server_locale(
        request: Request,
        body: ServerLocaleUpdateInput,
        owner_id: Owner,
    ) -> ServerLocaleView:
        del owner_id
        return await service(request).update_locale(body.locale, body.expected_version)
