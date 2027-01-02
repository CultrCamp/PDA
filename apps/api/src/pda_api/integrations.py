"""Integration (MCP) management API: single manager + widget capability (ADR-016)."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from pda_api.mail_mcp import is_mail_mcp_integration
from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception
from pda_mcp.bundled.seeding import ensure_bundled_integrations
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationLabelConflict,
    IntegrationMissing,
    IntegrationPrompt,
    IntegrationResource,
    IntegrationResourceTemplate,
    IntegrationTool,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerUnavailable,
    WidgetSpec,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.templates import TemplateValidationError
from pda_persistence.i18n import translate_server_message
from pda_persistence.integrations import IntegrationUnavailable

logger = logging.getLogger(__name__)

_STATUS = {
    "integration_missing": (404, "요청한 MCP 통합을 찾을 수 없습니다."),
    "integration_label_conflict": (409, "같은 이름의 MCP 통합이 이미 있습니다."),
    "command_not_allowed": (422, "허용되지 않은 STDIO 실행 명령입니다."),
    "cwd_not_allowed": (422, "허용되지 않은 STDIO 작업 디렉터리입니다."),
    "endpoint_not_allowed": (422, "MCP endpoint는 HTTPS 주소여야 합니다."),
    "auth_not_allowed": (422, "MCP HTTP 통합에만 인증을 설정할 수 있습니다."),
    "secret_required": (422, "인증 방식에 필요한 비밀값을 입력해 주세요."),
    "auth_header_required": (422, "인증 헤더 이름을 확인해 주세요."),
    "auth_query_param_required": (422, "인증 쿼리 파라미터 이름을 확인해 주세요."),
    "oauth2_token_url_required": (422, "OAuth2 토큰 URL을 입력해 주세요."),
    "oauth2_token_url_invalid": (422, "OAuth2 토큰 URL은 HTTPS여야 합니다."),
    "oauth2_client_id_required": (422, "OAuth2 Client ID를 입력해 주세요."),
    "oauth2_authorization_url_required": (422, "OAuth2 인증 URL을 입력해 주세요."),
    "oauth2_authorization_url_invalid": (422, "OAuth2 인증 URL은 HTTPS여야 합니다."),
    "oauth_discovery_failed": (
        503,
        "MCP 서버의 OAuth 설정을 자동으로 찾지 못했습니다.",
    ),
    "oauth_registration_failed": (
        503,
        "OAuth 클라이언트를 자동으로 등록하지 못했습니다.",
    ),
    "oauth_not_configured": (
        422,
        "OAuth2 Authorization Code 설정이 완료되지 않았습니다.",
    ),
    "oauth_state_invalid": (400, "OAuth2 인증 상태가 유효하지 않거나 만료되었습니다."),
    "oauth_exchange_failed": (503, "OAuth2 토큰 교환에 실패했습니다."),
    "oauth_not_authorized": (
        409,
        "OAuth2 인증이 필요합니다. 연동 화면에서 인증을 시작해 주세요.",
    ),
    "oauth_token_refresh_failed": (
        503,
        "OAuth2 토큰을 갱신하지 못했습니다. 다시 인증해 주세요.",
    ),
    "secret_missing": (
        409,
        "MCP 인증 비밀이 저장되지 않았습니다. 비밀값을 다시 입력해 주세요.",
    ),
    "integration_disabled": (409, "비활성화된 MCP 통합입니다."),
    "discovery_failed": (503, "MCP 서버에서 도구 목록을 가져오지 못했습니다."),
    "template_invalid": (422, "위젯 템플릿 형식이 올바르지 않습니다."),
    "template_too_large": (422, "위젯 템플릿이 허용 크기를 초과했습니다."),
    "template_required": (422, "위젯 템플릿이 필요합니다."),
    "guideline_required": (422, "위젯 가이드라인이 필요합니다."),
    "guideline_too_large": (422, "위젯 가이드라인이 허용 크기를 초과했습니다."),
    "params_schema_invalid": (422, "위젯 파라미터 스키마가 올바르지 않습니다."),
    "params_schema_too_large": (
        422,
        "위젯 파라미터 스키마가 허용 크기를 초과했습니다.",
    ),
    "request_timed_out_cf": (524, "요청 대기 시간이 초과되었습니다. 백그라운드에서 계속 처리 중일 수 있습니다."),
    "request_timed_out_server": (504, "서버에서 요청 대기 시간이 초과되었습니다."),
    "request_timed_out": (408, "브라우저에서 요청 대기 시간이 초과되었습니다."),
    "mail_mcp_managed_fields_immutable": (
        422,
        "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
    ),
}

_MAIL_MCP_IMMUTABLE_EXTRA_FIELDS = frozenset(
    {
        "widget_enabled",
        "kind",
        "auth_kind",
        "auth_scheme",
        "oauth2_authorize_url",
        "oauth2_scopes",
    }
)


class IntegrationList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Integration]


class IntegrationToolList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[IntegrationTool]


class IntegrationPromptList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[IntegrationPrompt]


class IntegrationResourceList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[IntegrationResource]
    templates: list[IntegrationResourceTemplate]


class WidgetList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[WidgetSpec]


class OAuthAuthorization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authorization_url: str
    redirect_uri: str


class OAuthClientMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str
    client_name: str
    client_uri: str
    redirect_uris: list[str]
    grant_types: list[str]
    response_types: list[str]
    token_endpoint_auth_method: str
    application_type: str


def _manager(request: Request) -> MCPManager:
    manager = getattr(request.app.state, "mcp_manager", None)
    if manager is None:
        manager = MCPManager(InMemoryIntegrationStore())
        request.app.state.mcp_manager = manager
    return manager


def _error(request: Request, status: int, code: str, message: str):
    from fastapi.responses import JSONResponse

    from pda_api.main import Error

    trace_id = getattr(request.state, "trace_id", None) or UUID(int=0)
    body = Error(code=code, message=message, trace_id=trace_id)
    return JSONResponse(body.model_dump(mode="json"), status_code=status)


async def seed_bundled_integrations(
    manager: MCPManager,
    owner_id: UUID,
    *,
    command: str | None,
    schedule_data_dir: Path,
    timezone: str,
) -> list[Integration]:
    """Register bundled MCPs once; failures leave the server usable and logged."""
    if command is None:
        logger.warning("bundled_mcp_command_missing")
        return []
    try:
        created = await ensure_bundled_integrations(
            manager,
            owner_id,
            command=command,
            schedule_data_dir=schedule_data_dir,
            timezone=timezone,
        )
    except Exception as exc:  # noqa: BLE001 - bundled seed failure stays non-fatal.
        exception_class, reason = classify_exception(exc)
        logger.error(
            "bundled_mcp_seed_failed exception_class=%s reason=%s",
            exception_class,
            reason,
        )
        return []
    if created:
        logger.info("bundled_mcp_seeded count=%s", len(created))
    return created


def install_integrations(
    app: FastAPI,
    authorize: Callable[[Request], Awaitable[UUID]],
    *,
    manager: MCPManager | None = None,
) -> MCPManager:
    existing = getattr(app.state, "mcp_manager", None)
    if manager is not None:
        app.state.mcp_manager = manager
    elif existing is None:
        origin = getattr(app.state, "origin", None)
        client_metadata_url = (
            f"{origin.rstrip('/')}/api/v1/integrations/oauth/client-metadata"
            if isinstance(origin, str) and origin.startswith("https://")
            else None
        )
        app.state.mcp_manager = MCPManager(
            InMemoryIntegrationStore(),
            client_metadata_url=client_metadata_url,
        )
    if getattr(app.state, "integrations_installed", False):
        return app.state.mcp_manager
    app.state.integrations_installed = True

    def handle(request: Request, code: str):
        status, fallback = _STATUS.get(
            code, (400, "MCP 통합 요청을 처리할 수 없습니다.")
        )
        locale = current_locale(request.app)
        key = f"integrations.{code}" if code in _STATUS else "integrations.fallback"
        message = translate_server_message(key, locale)
        if message == key:
            message = fallback
        return _error(request, status, code, message)

    @app.exception_handler(IntegrationTransportDenied)
    async def transport_denied(request: Request, exc: IntegrationTransportDenied):
        return handle(request, exc.code)

    @app.exception_handler(IntegrationLabelConflict)
    async def label_conflict(request: Request, exc: IntegrationLabelConflict):
        return handle(request, "integration_label_conflict")

    @app.exception_handler(MCPServerUnavailable)
    async def server_unavailable(request: Request, exc: MCPServerUnavailable):
        return handle(request, exc.code)

    @app.exception_handler(TemplateValidationError)
    async def template_invalid(request: Request, exc: TemplateValidationError):
        return handle(request, str(exc))

    @app.exception_handler(IntegrationMissing)
    async def missing(request: Request, exc: IntegrationMissing):
        return handle(request, "integration_missing")

    @app.exception_handler(IntegrationUnavailable)
    async def unavailable(request: Request, exc: IntegrationUnavailable):
        return _error(
            request,
            503,
            "integration_storage_unavailable",
            translate_server_message(
                "integrations.integration_storage_unavailable",
                current_locale(request.app),
            ),
        )

    Owner = Depends(authorize)

    @app.get("/api/v1/integrations/oauth/client-metadata")
    async def oauth_client_metadata(request: Request) -> OAuthClientMetadata:
        origin = getattr(request.app.state, "origin", None)
        if not isinstance(origin, str) or not origin.startswith("https://"):
            raise HTTPException(status_code=404)
        origin = origin.rstrip("/")
        host = (urlsplit(origin).hostname or "").lower()
        application_type = (
            "native" if host in {"localhost", "127.0.0.1", "::1"} else "web"
        )
        return OAuthClientMetadata(
            client_id=f"{origin}/api/v1/integrations/oauth/client-metadata",
            client_name="PDA",
            client_uri=origin,
            redirect_uris=[f"{origin}/api/v1/integrations/oauth/callback"],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
            application_type=application_type,
        )

    # The browser arrives here from the external IdP without the SameSite=strict
    # owner session, so this route is public and the single-use pending state
    # binds the callback to its owner, PKCE verifier and issuer.
    @app.get("/api/v1/integrations/oauth/callback")
    async def oauth_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        iss: str | None = None,
    ) -> RedirectResponse:
        target = "/settings/integrations"
        if error or not code or not state:
            return RedirectResponse(url=f"{target}?oauth=error", status_code=303)
        try:
            await _manager(request).complete_oauth(state, code, issuer_claim=iss)
        except IntegrationMissing:
            return RedirectResponse(
                url=f"{target}?oauth=error&reason=integration_missing",
                status_code=303,
            )
        except (IntegrationTransportDenied, MCPServerUnavailable) as exc:
            reason = quote(getattr(exc, "code", "oauth_exchange_failed"))
            return RedirectResponse(
                url=f"{target}?oauth=error&reason={reason}", status_code=303
            )
        return RedirectResponse(url=f"{target}?oauth=success", status_code=303)

    @app.get("/api/v1/integrations")
    async def list_integrations(
        request: Request, owner_id: UUID = Owner
    ) -> IntegrationList:
        items = await _manager(request).list_integrations(owner_id)
        return IntegrationList(items=items)

    @app.post("/api/v1/integrations", status_code=201)
    async def create_integration(
        request: Request, body: IntegrationCreate, owner_id: UUID = Owner
    ) -> Integration:
        return await _manager(request).register(owner_id, body)

    @app.get("/api/v1/integrations/{integration_id}")
    async def get_integration(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> Integration:
        return await _manager(request).get(owner_id, integration_id)

    @app.post("/api/v1/integrations/{integration_id}/refresh")
    async def refresh_integration(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> Integration:
        return await _manager(request).refresh(owner_id, integration_id)

    @app.patch("/api/v1/integrations/{integration_id}")
    async def update_integration(
        request: Request,
        integration_id: UUID,
        owner_id: UUID = Owner,
    ) -> Integration:
        manager = _manager(request)
        try:
            payload = await request.json()
        except json.JSONDecodeError, UnicodeDecodeError:
            raise HTTPException(status_code=422) from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422)
        if any(key in payload for key in _MAIL_MCP_IMMUTABLE_EXTRA_FIELDS):
            current = await manager.get(owner_id, integration_id)
            if is_mail_mcp_integration(current):
                return handle(request, "mail_mcp_managed_fields_immutable")
            raise HTTPException(status_code=422)
        try:
            body = IntegrationUpdate.model_validate(payload)
        except ValidationError:
            raise HTTPException(status_code=422) from None
        return await manager.update(owner_id, integration_id, body)

    @app.delete("/api/v1/integrations/{integration_id}")
    async def delete_integration(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> dict[str, bool]:
        await _manager(request).remove(owner_id, integration_id)
        return {"deleted": True}

    @app.post("/api/v1/integrations/{integration_id}/oauth/authorize")
    async def start_oauth(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> OAuthAuthorization:
        origin = getattr(request.app.state, "origin", None)
        if not isinstance(origin, str) or not origin:
            origin = request.headers.get("origin") or str(request.base_url).rstrip("/")
        redirect_uri = f"{origin.rstrip('/')}/api/v1/integrations/oauth/callback"
        url = await _manager(request).start_oauth(
            owner_id, integration_id, redirect_uri
        )
        return OAuthAuthorization(authorization_url=url, redirect_uri=redirect_uri)

    @app.get("/api/v1/integrations/{integration_id}/tools")
    async def list_integration_tools(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> IntegrationToolList:
        items = await _manager(request).list_tools(owner_id, integration_id)
        return IntegrationToolList(items=items)

    @app.get("/api/v1/integrations/{integration_id}/prompts")
    async def list_integration_prompts(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> IntegrationPromptList:
        items = await _manager(request).list_prompts(owner_id, integration_id)
        return IntegrationPromptList(items=items)

    @app.get("/api/v1/integrations/{integration_id}/resources")
    async def list_integration_resources(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> IntegrationResourceList:
        manager = _manager(request)
        resources = await manager.list_resources(owner_id, integration_id)
        templates = await manager.list_resource_templates(owner_id, integration_id)
        return IntegrationResourceList(items=resources, templates=templates)

    @app.get("/api/v1/integrations/{integration_id}/widgets")
    async def list_integration_widgets(
        request: Request, integration_id: UUID, owner_id: UUID = Owner
    ) -> WidgetList:
        items = await _manager(request).list_widgets(owner_id, integration_id)
        return WidgetList(items=items)

    return app.state.mcp_manager


__all__ = ["install_integrations", "seed_bundled_integrations"]
