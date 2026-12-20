import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from runpy import run_path
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, StringConstraints
from starlette.exceptions import HTTPException

from pda_persistence.chat import (
    ChatCapacity,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRepository,
    ChatUnavailable,
    Conversation,
    Message,
    Turn,
)

type Authorize = Callable[[Request], Awaitable[UUID]]


class Liveness(TypedDict):
    status: Literal["ok"]


class Error(BaseModel):
    code: str
    message: str
    trace_id: UUID


class TurnInput(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]


class MessagePage(BaseModel):
    items: list[Message]
    next_cursor: int | None


class EventPage(BaseModel):
    items: list[ChatEvent]
    next_cursor: int | None


async def _deny(_request: Request) -> UUID:
    raise HTTPException(401)


def create_app(
    *,
    authorize: Authorize = _deny,
    origin: str | None = None,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="AI Companion API",
        version="1.0.0",
        openapi_url="/api/v1/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        responses={
            status: {"model": Error} for status in (401, 403, 404, 409, 422, 429, 503)
        },
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Any) -> Response:
        request.state.trace_id = uuid4()
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Trace-Id"] = str(request.state.trace_id)
        return response

    def error(request: Request, status: int, code: str, message: str) -> Response:
        body = Error(code=code, message=message, trace_id=request.state.trace_id)
        return JSONResponse(body.model_dump(mode="json"), status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, _exc: RequestValidationError) -> Response:
        return error(request, 422, "invalid_request", "입력값을 확인해 주세요.")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        code, message = {
            401: ("auth_required", "인증된 소유자 세션이 필요합니다."),
            403: ("origin_denied", "이 페이지에서 요청을 보낼 수 없습니다."),
            404: ("not_found", "요청한 항목을 찾을 수 없습니다."),
        }.get(exc.status_code, ("request_error", "요청을 처리할 수 없습니다."))
        response = error(request, exc.status_code, code, message)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(ChatMissing)
    async def missing(request: Request, _exc: ChatMissing) -> Response:
        return error(request, 404, "not_found", "요청한 항목을 찾을 수 없습니다.")

    @app.exception_handler(ChatConflict)
    async def conflict(request: Request, _exc: ChatConflict) -> Response:
        return error(request, 409, "idempotency_conflict", "이미 사용된 요청 ID입니다.")

    @app.exception_handler(ChatCapacity)
    async def capacity(request: Request, _exc: ChatCapacity) -> Response:
        return error(
            request, 429, "queue_full", "대기 중인 메시지를 처리하고 있습니다."
        )

    @app.exception_handler(ChatUnavailable)
    async def unavailable(request: Request, _exc: ChatUnavailable) -> Response:
        return error(
            request, 503, "storage_unavailable", "대화 저장소에 연결할 수 없습니다."
        )

    async def owner(request: Request) -> UUID:
        owner_id = await authorize(request)
        if request.method != "GET" and (
            origin is None or request.headers.get("origin") != origin
        ):
            raise HTTPException(403)
        return owner_id

    def repository(request: Request) -> ChatRepository:
        store = getattr(request.app.state, "chat", None)
        if store is None:
            raise ChatUnavailable
        return store

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/health/live")
    async def liveness() -> Liveness:
        return {"status": "ok"}

    @app.get("/api/v1/conversations/active")
    async def active(request: Request, owner_id: Owner) -> Conversation:
        return await repository(request).active(owner_id)

    @app.get("/api/v1/messages")
    async def messages(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> MessagePage:
        items = await repository(request).messages(owner_id, after, limit + 1)
        return MessagePage(
            items=items[:limit],
            next_cursor=items[limit - 1].sequence if len(items) > limit else None,
        )

    @app.post("/api/v1/turns", status_code=202)
    async def submit(
        request: Request,
        body: TurnInput,
        idempotency_key: Annotated[UUID, Header()],
        owner_id: Owner,
    ) -> Turn:
        turn = await repository(request).submit(
            owner_id, idempotency_key, body.text, request.state.trace_id
        )
        wakeup = getattr(request.app.state, "wakeup", None)
        if wakeup is not None:
            await wakeup.signal()
        return turn

    @app.put("/api/v1/turns/{turn_id}/cancellation")
    async def cancel(request: Request, turn_id: UUID, owner_id: Owner) -> Turn:
        return await repository(request).cancel(owner_id, turn_id)

    @app.get("/api/v1/events")
    async def events(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> EventPage:
        items = await repository(request).events(owner_id, after, limit + 1)
        return EventPage(
            items=items[:limit],
            next_cursor=items[limit - 1].seq if len(items) > limit else None,
        )

    @app.get(
        "/api/v1/events/stream",
        response_class=StreamingResponse,
        responses={
            200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}
        },
    )
    async def stream(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        last_event_id: Annotated[int | None, Header(ge=0, le=2**63 - 1)] = None,
    ) -> StreamingResponse:
        store = repository(request)
        cursor = max(after, last_event_id or 0)
        initial = await store.events(owner_id, cursor, 100)

        async def frames() -> AsyncIterator[str]:
            nonlocal cursor
            batch = initial
            # Reconnect periodically to revalidate the authenticated session.
            for _ in range(120):
                try:
                    authenticated_owner = await authorize(request)
                except HTTPException:
                    return
                if authenticated_owner != owner_id:
                    return
                for event in batch:
                    cursor = event.seq
                    yield f"id: {cursor}\ndata: {event.model_dump_json()}\n\n"
                if not batch:
                    yield ": keepalive\n\n"
                if len(batch) < 100:
                    await asyncio.sleep(0.25)
                try:
                    batch = await store.events(owner_id, cursor, 100)
                except ChatUnavailable:
                    return

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    return app


def _app_for_process() -> FastAPI:
    # This opt-in is for the repository's local Uvicorn reloader. Test code
    # and the marker are absent from the installed application and its image.
    if "pda_api.main:app" in sys.argv and "--reload" in sys.argv:
        workspace = Path(__file__).resolve().parents[4]
        marker = workspace / "deploy" / ".smoke-preview.local"
        if marker.is_file():
            fixture = run_path(str(workspace / "tests" / "local_chat_preview.py"))
            return fixture["create_preview_app"](create_app)
    return create_app()


app = _app_for_process()
