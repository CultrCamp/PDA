"""Authenticated tool boundary; effects are provided only by server adapters."""

import time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from starlette.exceptions import HTTPException

from pda_api.auth import AuthService
from pda_security.service import ToolService
from pda_security.tools import (
    ApprovalGrant,
    ApprovalSigner,
    ExecutionReceipt,
    Identifier,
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


class ExecuteRequest(ToolRequest):
    approval_token: Annotated[str, Field(max_length=256)] | None = None


class ToolProposal(ToolCall):
    normalized_arguments: dict[str, JsonValue]


def install_tools(
    app: FastAPI,
    auth: AuthService,
    store: ToolStore | None = None,
    registry: ToolRegistry | None = None,
    *,
    approval_key: bytes | None = None,
) -> ToolService:
    signer = ApprovalSigner(approval_key) if approval_key is not None else None
    existing = getattr(app.state, "tools", None)
    if isinstance(existing, ToolService):
        existing.repository, existing.registry, existing.signer = (
            store,
            registry or ToolRegistry(),
            signer,
        )
        return existing
    service = ToolService(store, registry or ToolRegistry(), signer)
    app.state.tools = service

    async def principal(request: Request, *, revalidate: bool = False) -> Principal:
        owner_id = await auth.authorize(request, revalidate=revalidate)
        failure = None
        identity = None
        async with auth.transaction() as tx:
            now = time.time()
            try:
                if not revalidate:
                    auth.rate(tx.state, "tools", now)
                session_id = None
                if auth.settings.mode == "enforce":
                    session = auth.session(tx.state, request, now)
                    if request.method not in ("GET", "HEAD"):
                        auth.csrf(session, request)
                    session_id = session.id
                identity = Principal(
                    owner_id=owner_id,
                    session_id=session_id,
                    mode=auth.settings.mode,
                    authenticated=auth.settings.mode == "enforce",
                )
            except HTTPException as exc:
                failure = exc
                tx.audit.append(
                    auth.audit_record(tx.state, request, "session_access", now, exc)
                )
        if failure:
            raise failure
        if identity is None:
            raise HTTPException(401)
        return identity

    @app.exception_handler(ToolError)
    async def tool_error(request: Request, exc: ToolError):
        return JSONResponse(
            {
                "code": exc.code,
                "message": "도구 정책 또는 실행 상태를 확인해 주세요.",
                "trace_id": str(request.state.trace_id),
            },
            status_code=exc.status,
        )

    @app.post("/api/v1/tools/calls", status_code=201)
    async def prepare(
        request: Request, body: ToolRequest, idempotency_key: Annotated[UUID, Header()]
    ) -> ToolProposal:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        call = await service.prepare(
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
        _, normalized, _ = service.resolve(body.tool_id, body.arguments, call.principal)
        return ToolProposal(
            **call.model_dump(), normalized_arguments=normalized.model_dump(mode="json")
        )

    @app.post("/api/v1/tools/calls/{call_id}/approval")
    async def approve(
        call_id: UUID, body: ToolRequest, request: Request
    ) -> ApprovalGrant:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        return await service.approve(reader, call_id, body.tool_id, body.arguments)

    @app.post("/api/v1/tools/calls/{call_id}/execution")
    async def execute(
        call_id: UUID, body: ExecuteRequest, request: Request
    ) -> ExecutionReceipt:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        return await service.execute(
            reader, call_id, body.tool_id, body.arguments, body.approval_token
        )

    @app.get("/api/v1/tools/calls/{call_id}")
    async def get(call_id: UUID, request: Request) -> ToolCall:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        return await service.get(reader, call_id)

    return service
