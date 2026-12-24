from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pda_memory import (
    FactKind,
    MemoryArea,
    MemoryConflict,
    MemoryEngine,
    MemoryExport,
    MemoryLayer,
    MemoryLink,
    MemoryMissing,
    MemoryProposal,
    MemoryQuery,
    MemoryRecord,
    MemoryRevision,
    MemoryScope,
    MemorySource,
    MemoryStatus,
    MemoryType,
    MemoryUnavailable,
)
from pda_persistence.chat import ChatMissing, ChatUnavailable


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MemoryCreateInput(_Input):
    type: MemoryType
    area: MemoryArea
    layer: MemoryLayer = "long_term"
    scope_kind: MemoryScope = "owner_shared"
    character_id: UUID | None = None
    content: str = Field(min_length=1, max_length=4000)
    fact_kind: FactKind = "explicit"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    pinned: bool = False
    reason: str = Field(default="", max_length=500)


class MemoryUpdateInput(_Input):
    expected_version: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=4000)
    fact_kind: FactKind
    confidence: float = Field(ge=0.0, le=1.0)
    importance: float = Field(ge=0.0, le=1.0)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    pinned: bool | None = None
    layer: MemoryLayer
    reason: str = Field(default="", max_length=500)


class MemoryPinInput(_Input):
    expected_version: int = Field(ge=1)
    pinned: bool


class MemoryPage(_Input):
    items: list[MemoryRecord]


class MemoryHistoryPage(_Input):
    items: list[MemoryRevision]


class MemoryLinksPage(_Input):
    items: list[MemoryLink]


def _manual_source(now: datetime) -> tuple[MemorySource, ...]:
    return (
        MemorySource(
            source_kind="manual",
            source_time=now,
            citation_label="user",
        ),
    )


def install_memories(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def engine(request: Request) -> MemoryEngine:
        value = getattr(request.app.state, "memory", None)
        if not isinstance(value, MemoryEngine):
            raise MemoryUnavailable
        return value

    async def active_character(request: Request, owner_id: UUID) -> UUID | None:
        characters = getattr(request.app.state, "characters", None)
        if characters is None:
            return None
        try:
            bundle = await characters.active(owner_id)
        except Exception:  # noqa: BLE001 - absent mapping means shared only
            return None
        return bundle.id

    async def store_character(
        request: Request, owner_id: UUID, character_id: UUID
    ) -> None:
        characters = getattr(request.app.state, "characters", None)
        if characters is None:
            raise MemoryUnavailable
        try:
            await characters.get(owner_id, character_id)
        except ChatMissing as exc:
            raise MemoryMissing from exc

    async def memory_context(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
        character_id: UUID | None = None,
        scope: MemoryScope | None = None,
    ) -> tuple[UUID | None, MemoryScope | None]:
        if character_id is not None:
            await store_character(request, owner_id, character_id)
            if scope == "owner_shared":
                raise MemoryConflict("incompatible_memory_scope")
            return character_id, "character"
        return await active_character(request, owner_id), scope

    def visible(
        record: MemoryRecord, context: tuple[UUID | None, MemoryScope | None]
    ) -> bool:
        character_id, scope = context
        if record.scope_kind == "owner_shared":
            return scope != "character"
        return scope != "owner_shared" and record.character_id == character_id

    async def source_view(
        request: Request,
        owner_id: UUID,
        sources: tuple[MemorySource, ...],
        context: tuple[UUID | None, MemoryScope | None],
    ) -> tuple[MemorySource, ...]:
        character_id, scope = context
        result = []
        for source in sources:
            restricted = (
                source.source_deleted
                or (
                    source.source_kind == "conversation"
                    and (source.source_character_id is None or scope == "owner_shared")
                )
                or (
                    source.source_character_id is not None
                    and source.source_character_id != character_id
                )
            )
            if source.ref_id is not None:
                restricted = True
            if source.source_kind == "conversation" and not restricted:
                chat = getattr(request.app.state, "chat", None)
                verified = False
                if chat is not None and source.conversation_id is not None:
                    try:
                        conversation = await chat.conversation(
                            owner_id, source.conversation_id
                        )
                        verified = (
                            conversation.character_id == character_id
                            and not conversation.ephemeral
                            and conversation.status != "deleted"
                        )
                    except ChatMissing, ChatUnavailable:
                        pass
                restricted = not verified
            if source.source_kind != "conversation" and any(
                pointer is not None
                for pointer in (
                    source.conversation_id,
                    source.turn_id,
                    source.message_id,
                )
            ):
                restricted = True
            result.append(
                MemorySource(
                    source_kind=source.source_kind,
                    source_character_id=source.source_character_id,
                    source_time=source.source_time,
                    source_deleted=source.source_deleted,
                )
                if restricted
                else source.model_copy(
                    update={"turn_id": None, "message_id": None, "ref_id": None}
                )
            )
        return tuple(result)

    async def record_view(
        request: Request,
        owner_id: UUID,
        record: MemoryRecord,
        context: tuple[UUID | None, MemoryScope | None],
    ) -> MemoryRecord:
        return record.model_copy(
            update={
                "sources": await source_view(request, owner_id, record.sources, context)
            }
        )

    async def scoped_record(
        request: Request,
        owner_id: UUID,
        memory_id: UUID,
        context: tuple[UUID | None, MemoryScope | None],
    ) -> MemoryRecord:
        record = await engine(request).get(owner_id, memory_id)
        if not visible(record, context):
            raise MemoryMissing
        return record

    @app.get("/api/v1/memories")
    async def search(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
        query: str | None = Query(default=None, max_length=500),
        layer: Annotated[list[MemoryLayer] | None, Query()] = None,
        type: Annotated[list[MemoryType] | None, Query()] = None,
        area: Annotated[list[MemoryArea] | None, Query()] = None,
        scope: MemoryScope | None = None,
        include_shared: bool = True,
        pinned: bool | None = None,
        status: Annotated[list[MemoryStatus] | None, Query()] = None,
        include_expired: bool = False,
        valid_at: datetime | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        character_id: UUID | None = None,
    ) -> MemoryPage:
        memory_query = MemoryQuery(
            query=query,
            layers=tuple(layer or ()),
            types=tuple(type or ()),
            areas=tuple(area or ()),
            scope_kind=scope,
            include_shared=include_shared,
            pinned=pinned,
            statuses=tuple(status) if status else ("active",),
            include_expired=include_expired,
            valid_at=valid_at,
            limit=limit,
        )
        allowed = await active_character(request, owner_id)
        if character_id is not None:
            # Character-scoped view is limited to an existing character owned by the owner.
            await store_character(request, owner_id, character_id)
            items = await engine(request).search(
                owner_id,
                memory_query,
                allowed_character_id=allowed,
                character_id=character_id,
            )
        else:
            items = await engine(request).search(
                owner_id, memory_query, allowed_character_id=allowed
            )
        context = (character_id or allowed, "character" if character_id else scope)
        return MemoryPage(
            items=[
                await record_view(request, owner_id, item, context) for item in items
            ]
        )

    @app.get("/api/v1/memories/export")
    async def export(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryExport:
        data = await engine(request).export(owner_id)
        records = tuple(
            [
                await record_view(request, owner_id, item, context)
                for item in data.memories
                if visible(item, context)
            ]
        )
        ids = {item.id for item in records}
        return MemoryExport(
            exported_at=data.exported_at,
            memories=records,
            revisions=tuple(
                [
                    item.model_copy(
                        update={
                            "sources": await source_view(
                                request, owner_id, item.sources, context
                            )
                        }
                    )
                    for item in data.revisions
                    if item.memory_id in ids
                ]
            ),
            links=tuple(
                item
                for item in data.links
                if item.from_memory_id in ids and item.to_memory_id in ids
            ),
            tombstones=tuple(item for item in data.tombstones if item.entity_id in ids),
        )

    @app.post("/api/v1/memories", status_code=201)
    async def create(
        request: Request,
        body: MemoryCreateInput,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> MemoryRecord:
        now = datetime.now(UTC)
        character_id = body.character_id
        if body.scope_kind == "character" and character_id is None:
            character_id = await active_character(request, owner_id)
        if body.scope_kind == "owner_shared" and body.character_id is not None:
            raise MemoryConflict("owner_shared_must_not_bind_character")
        if body.scope_kind == "character" and character_id is not None:
            await store_character(request, owner_id, character_id)
        proposal = MemoryProposal(
            op="create",
            type=body.type,
            area=body.area,
            layer=body.layer,
            scope_kind=body.scope_kind,
            character_id=character_id if body.scope_kind == "character" else None,
            content=body.content,
            sources=_manual_source(now),
            fact_kind=body.fact_kind,
            confidence=body.confidence,
            importance=body.importance,
            valid_from=body.valid_from,
            valid_to=body.valid_to,
            pinned=body.pinned,
            reason=body.reason,
        )
        context = (character_id, body.scope_kind)
        outcome = await engine(request).apply(owner_id, proposal, actor="user", now=now)
        if outcome.memory is None:
            raise MemoryConflict(outcome.reason or "memory_not_created")
        return await record_view(request, owner_id, outcome.memory, context)

    @app.get("/api/v1/memories/{memory_id}")
    async def detail(
        request: Request,
        memory_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryRecord:
        return await record_view(
            request,
            owner_id,
            await scoped_record(request, owner_id, memory_id, context),
            context,
        )

    @app.get("/api/v1/memories/{memory_id}/history")
    async def history(
        request: Request,
        memory_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryHistoryPage:
        await scoped_record(request, owner_id, memory_id, context)
        return MemoryHistoryPage(
            items=[
                revision.model_copy(
                    update={
                        "sources": await source_view(
                            request, owner_id, revision.sources, context
                        )
                    }
                )
                for revision in await engine(request).history(owner_id, memory_id)
            ]
        )

    @app.get("/api/v1/memories/{memory_id}/links")
    async def links(
        request: Request,
        memory_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryLinksPage:
        await scoped_record(request, owner_id, memory_id, context)
        items = []
        for link in await engine(request).links(owner_id, memory_id):
            try:
                await scoped_record(request, owner_id, link.from_memory_id, context)
                await scoped_record(request, owner_id, link.to_memory_id, context)
            except MemoryMissing:
                continue
            items.append(link)
        return MemoryLinksPage(items=items)

    @app.patch("/api/v1/memories/{memory_id}")
    async def update(
        request: Request,
        memory_id: UUID,
        body: MemoryUpdateInput,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryRecord:
        service = engine(request)
        current = await scoped_record(request, owner_id, memory_id, context)
        now = datetime.now(UTC)
        proposal = MemoryProposal(
            op="update",
            type=current.type,
            area=current.area,
            layer=body.layer,
            scope_kind=current.scope_kind,
            character_id=current.character_id,
            content=body.content,
            sources=_manual_source(now),
            fact_kind=body.fact_kind,
            confidence=body.confidence,
            importance=body.importance,
            valid_from=body.valid_from,
            valid_to=body.valid_to,
            pinned=current.pinned if body.pinned is None else body.pinned,
            existing_id=memory_id,
            expected_version=body.expected_version,
            reason=body.reason,
        )
        outcome = await service.apply(owner_id, proposal, actor="user", now=now)
        if outcome.memory is None:
            raise MemoryConflict(outcome.reason or "memory_not_updated")
        return await record_view(request, owner_id, outcome.memory, context)

    @app.post("/api/v1/memories/{memory_id}/pin")
    async def pin(
        request: Request,
        memory_id: UUID,
        body: MemoryPinInput,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
    ) -> MemoryRecord:
        service = engine(request)
        current = await scoped_record(request, owner_id, memory_id, context)
        now = datetime.now(UTC)
        proposal = MemoryProposal(
            op="pin",
            type=current.type,
            area=current.area,
            layer=current.layer,
            scope_kind=current.scope_kind,
            character_id=current.character_id,
            pinned=body.pinned,
            existing_id=memory_id,
            expected_version=body.expected_version,
        )
        outcome = await service.apply(owner_id, proposal, actor="user", now=now)
        if outcome.memory is None:
            raise MemoryConflict(outcome.reason or "memory_not_pinned")
        return await record_view(request, owner_id, outcome.memory, context)

    @app.delete("/api/v1/memories/{memory_id}")
    async def delete(
        request: Request,
        memory_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
        context: Annotated[
            tuple[UUID | None, MemoryScope | None], Depends(memory_context)
        ],
        expected_version: int = Query(ge=1),
    ) -> MemoryRecord:
        service = engine(request)
        current = await scoped_record(request, owner_id, memory_id, context)
        now = datetime.now(UTC)
        proposal = MemoryProposal(
            op="delete",
            type=current.type,
            area=current.area,
            layer=current.layer,
            scope_kind=current.scope_kind,
            character_id=current.character_id,
            existing_id=memory_id,
            expected_version=expected_version,
        )
        outcome = await service.apply(owner_id, proposal, actor="user", now=now)
        if outcome.memory is None:
            raise MemoryConflict(outcome.reason or "memory_not_deleted")
        return await record_view(request, owner_id, outcome.memory, context)

    @app.exception_handler(MemoryMissing)
    async def missing(request: Request, exc: MemoryMissing):
        return JSONResponse(
            status_code=404,
            content={
                "code": "memory_missing",
                "message": "기억을 찾을 수 없습니다.",
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(MemoryConflict)
    async def conflict(request: Request, exc: MemoryConflict):
        return JSONResponse(
            status_code=409,
            content={
                "code": str(exc) or "memory_conflict",
                "message": "기억 버전 또는 상태를 확인해 주세요.",
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(MemoryUnavailable)
    async def unavailable(request: Request, exc: MemoryUnavailable):
        return JSONResponse(
            status_code=503,
            content={
                "code": "memory_storage_unavailable",
                "message": "기억 저장소를 사용할 수 없습니다.",
                "trace_id": str(request.state.trace_id),
            },
        )
