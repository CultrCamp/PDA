"""Authenticated tool boundary; effects are provided only by server adapters."""

from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, JsonValue
from starlette.exceptions import HTTPException

from pda_api.auth import AuthFailure, AuthService, digest, utc_now
from pda_api.server_locale import current_locale
from pda_api.source_tools import owner_source_service
from pda_persistence.i18n import translate_server_message
from pda_security.permission_filter import MCPPermissionFilter
from pda_security.service import ToolService
from pda_security.tools import (
    TOOL_ERROR_FALLBACK,
    TOOL_ERROR_MESSAGES,
    ExecutionReceipt,
    Identifier,
    MailSendPolicy,
    Principal,
    ToolCall,
    ToolError,
    ToolRegistry,
    ToolStore,
    Trace,
)


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_id: Identifier
    arguments: dict[str, JsonValue]


class ToolProposal(ToolCall):
    normalized_arguments: dict[str, JsonValue]


def install_tools(
    app: FastAPI,
    auth: AuthService,
    store: ToolStore | None = None,
    registry: ToolRegistry | None = None,
    mail_send: MailSendPolicy | None = None,
    permission_filter: MCPPermissionFilter | None = None,
) -> ToolService:
    existing = getattr(app.state, "tools", None)
    if isinstance(existing, ToolService):
        existing.repository = store
        existing.registry = registry or ToolRegistry()
        existing.mail_send = mail_send
        if permission_filter is not None:
            existing.permission_filter = permission_filter
        return existing
    service = ToolService(
        store,
        registry or ToolRegistry(),
        mail_send=mail_send,
        permission_filter=permission_filter,
    )
    app.state.tools = service

    async def principal(
        request: Request,
        *,
        revalidate: bool = False,
        operation: Literal["prepare", "execute", "read"],
    ) -> Principal:
        owner_id = await auth.authorize(request, revalidate=revalidate, purpose="tool")
        failure = None
        identity = None
        async with auth.transaction() as tx:
            now_dt = utc_now()
            try:
                if not revalidate:
                    allowed = await tx.credentials.try_record_attempt(
                        bucket_hash=digest(f"tool:{owner_id}:{operation}"),
                        now=now_dt,
                        limit=auth.settings.tool_limit,
                        window_seconds=auth.settings.tool_window,
                    )
                    if not allowed:
                        raise AuthFailure(429, "rate_limited")
                session_id = None
                if auth.settings.mode == "enforce":
                    session = await auth.resolve_session(
                        tx, request, now_dt, revalidate=revalidate
                    )
                    if request.method not in ("GET", "HEAD"):
                        auth.csrf(session, request)
                    session_id = session.session_id
                identity = Principal(
                    owner_id=owner_id,
                    session_id=session_id,
                    mode=auth.settings.mode,
                    authenticated=auth.settings.mode == "enforce",
                )
            except HTTPException as exc:
                failure = exc
                await tx.append_audit(
                    await auth.audit_record(tx, request, "session_access", now_dt, exc)
                )
        if failure:
            raise failure
        if identity is None:
            raise HTTPException(401)
        return identity

    @app.exception_handler(ToolError)
    async def tool_error(request: Request, exc: ToolError):
        locale = current_locale(request.app)
        if exc.code in TOOL_ERROR_MESSAGES:
            key = f"tool.{exc.code}"
            message = translate_server_message(key, locale)
            if message == key:
                message = TOOL_ERROR_MESSAGES[exc.code]
        else:
            key = "tool.fallback"
            message = translate_server_message(key, locale)
            if message == key:
                message = TOOL_ERROR_FALLBACK
        return JSONResponse(
            {
                "code": exc.code,
                "message": message,
                "trace_id": str(request.state.trace_id),
            },
            status_code=exc.status,
        )

    async def resolve_service(request: Request, tool_id: str) -> ToolService:
        if tool_id in service.registry.tools or "." not in tool_id:
            return service
        owner = await auth.authorize(request, purpose="tool")
        return await owner_source_service(app, service, owner, tool_id)

    @app.post("/api/v1/tools/calls", status_code=201)
    async def prepare(
        request: Request, body: ToolRequest, idempotency_key: Annotated[UUID, Header()]
    ) -> ToolProposal:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate, operation="prepare")

        bound = await resolve_service(request, body.tool_id)
        call = await bound.prepare(
            reader,
            Trace(
                correlation_id=request.state.trace_id,
                request_id=uuid4(),
                job_id=uuid4(),
            ),
            body.tool_id,
            body.arguments,
            idempotency_key,
        )
        _, normalized, _ = await bound.resolve_async(
            body.tool_id, body.arguments, call.principal
        )
        return ToolProposal(
            **call.model_dump(), normalized_arguments=normalized.model_dump(mode="json")
        )

    @app.post("/api/v1/tools/calls/{call_id}/execution")
    async def execute(
        call_id: UUID, body: ToolRequest, request: Request
    ) -> ExecutionReceipt:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate, operation="execute")

        bound = await resolve_service(request, body.tool_id)
        return await bound.execute(reader, call_id, body.tool_id, body.arguments)

    @app.get("/api/v1/tools/calls/{call_id}")
    async def get(call_id: UUID, request: Request) -> ToolCall:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate, operation="read")

        return await service.get(reader, call_id)

    return service
