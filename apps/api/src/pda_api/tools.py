"""Authenticated tool boundary; effects are provided only by server adapters."""

import time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, JsonValue
from starlette.exceptions import HTTPException

from pda_api.auth import AuthService
from pda_security.service import ToolService
from pda_security.tools import (
    ExecutionReceipt,
    Identifier,
    Principal,
    ToolCall,
    ToolError,
    ToolRegistry,
    ToolStore,
    Trace,
)

# ADR-017: technical errors report cause and remedy instead of approval waits.
# The work-order list is covered plus additional codes the ToolService can raise,
# so every ToolError surfaces an actionable Korean message.
TOOL_ERROR_MESSAGES: dict[str, str] = {
    "immutable_deny": "서버 변경, 이메일 변경, 결제, 셸, Docker 소켓 도구는 정책상 항상 거부됩니다.",
    "tool_disabled": "비활성화된 도구입니다. 도구를 활성화한 뒤 다시 시도해 주세요.",
    "tool_scope_denied": "현재 역할로는 이 도구를 사용할 수 없습니다. 서버 도구 범위를 확인해 주세요.",
    "resource_scope_denied": "허용된 리소스 범위를 벗어난 요청입니다. 대상 리소스 범위를 확인해 주세요.",
    "mail_read_state_not_verified": "이메일 조회는 read-state를 변경하지 않는 MCP 도구만 허용됩니다.",
    "tool_arguments_changed": "요청된 인수 또는 리소스가 호출 생성 시점과 다릅니다. 새 호출을 생성해 주세요.",
    "tool_call_expired": "호출 유효 시간이 지났습니다. 새 호출을 생성해 주세요.",
    "tool_call_already_claimed": "이미 실행되었거나 실행 중인 호출입니다. 중복 실행하지 않습니다.",
    "idempotency_conflict": "같은 Idempotency-Key로 다른 요청이 접수되었습니다. 요청 인수를 확인해 주세요.",
    "legacy_approval_record_obsolete": "과거 승인 대기 호출은 더 이상 실행할 수 없습니다. 새 호출을 생성해 주세요.",
    "policy_changed": "도구 정책이 변경되었습니다. 새 호출을 생성해 주세요.",
    "tool_definition_changed": "도구 정의가 변경되었습니다. 새 호출을 생성해 주세요.",
    "invalid_arguments": "도구 인수 형식이 올바르지 않습니다. 인수 스키마를 확인해 주세요.",
    "unknown_tool": "등록되지 않은 도구입니다. 도구 ID를 확인해 주세요.",
    "tool_storage_unavailable": "도구 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "tool_call_missing": "요청한 도구 호출을 찾을 수 없습니다.",
    "principal_changed": "인증 상태가 변경되었습니다. 다시 인증한 뒤 시도해 주세요.",
    "policy_missing": "이 도구 효과에 대한 정책이 없습니다.",
    "tool_call_state_conflict": "도구 호출 상태가 실행 완료 처리와 충돌합니다.",
}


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
) -> ToolService:
    existing = getattr(app.state, "tools", None)
    if isinstance(existing, ToolService):
        existing.repository = store
        existing.registry = registry or ToolRegistry()
        return existing
    service = ToolService(store, registry or ToolRegistry())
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
                "message": TOOL_ERROR_MESSAGES.get(
                    exc.code, "도구 정책 또는 실행 상태를 확인해 주세요."
                ),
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

    @app.post("/api/v1/tools/calls/{call_id}/execution")
    async def execute(
        call_id: UUID, body: ToolRequest, request: Request
    ) -> ExecutionReceipt:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        return await service.execute(reader, call_id, body.tool_id, body.arguments)

    @app.get("/api/v1/tools/calls/{call_id}")
    async def get(call_id: UUID, request: Request) -> ToolCall:
        async def reader(*, revalidate: bool = False) -> Principal:
            return await principal(request, revalidate=revalidate)

        return await service.get(reader, call_id)

    return service
