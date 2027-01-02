from collections.abc import Awaitable, Callable
from dataclasses import replace
from itertools import islice
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pda_api.server_locale import current_locale
from pda_memory.hybrid import (
    HybridSearchEngine,
    HybridSearchQuery,
    HybridSearchResult,
    ProvenanceRecord,
    TargetProvenance,
)
from pda_memory.knowledge import (
    EmbeddingSpace,
    IndexLagStatus,
    KnowledgeConflictLink,
    KnowledgeDocument,
    KnowledgeDocumentInput,
    KnowledgeDocumentSummary,
    KnowledgeDocumentUpdate,
    KnowledgeIndexingService,
    KnowledgeTombstone,
    ScopedSearchGrant,
    ScopeMode,
    TargetDependency,
    TargetDependencyInput,
    TargetInput,
    TargetRecord,
)
from pda_memory.model import (
    ConflictResolutionState,
    DependencyKind,
    EmbeddingSpaceSwitchError,
    KnowledgeAccessDenied,
    KnowledgeConflict,
    KnowledgeConflictKind,
    KnowledgeMissing,
    KnowledgeUnavailable,
    KnowledgeValidationError,
    MemoryArea,
    TemporaryConversationForbidden,
)
from pda_persistence.characters import CharacterConflict
from pda_persistence.chat import ChatMissing
from pda_persistence.i18n import translate_server_message
from pda_providers.embedding import (
    EmbeddingDimensionMismatchError,
    EmbeddingMetric,
    EmbeddingProvider,
    EmbeddingProviderError,
)

type EmbeddingProviderResolver = Callable[
    [UUID, int, EmbeddingSpace | None], Awaitable[EmbeddingProvider | None]
]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentCreate(KnowledgeDocumentInput):
    temporary: bool = False


class DocumentPatch(KnowledgeDocumentUpdate):
    expected_version: int = Field(ge=1)


class IndexedDocument(BaseModel):
    document: KnowledgeDocument
    index_lag: IndexLagStatus
    index_state: EmbeddingSpace | None


class DocumentDetail(BaseModel):
    document: KnowledgeDocument
    provenance: ProvenanceRecord
    conflicts: tuple[KnowledgeConflictLink, ...]
    targets: tuple[TargetProvenance, ...]


class ConflictInput(_Input):
    to_document_id: UUID
    kind: KnowledgeConflictKind
    resolution_state: ConflictResolutionState = "open"
    note: str = ""


class SearchInput(_Input):
    query: str = Field(min_length=1, max_length=4000)
    areas: tuple[MemoryArea, ...] | None = None
    scope_mode: ScopeMode = "active_context"
    character_id: UUID | None = None
    document_ids: tuple[UUID, ...] | None = Field(default=None, max_length=200)
    max_results: int | None = Field(default=None, ge=1)
    max_token_budget: int | None = Field(default=None, ge=1)


class ReindexInput(_Input):
    dimensions: int = Field(ge=1, le=16000)
    metric: EmbeddingMetric = "cosine"


class DependencyInput(_Input):
    to_target_id: UUID
    kind: DependencyKind = "depends_on"


class Page[T](BaseModel):
    items: tuple[T, ...]


def _public_document[T: KnowledgeDocumentSummary](document: T) -> T:
    # A shared derived fact does not authorize the original conversation.
    # Preserve stored origins until a source resolver can verify them separately.
    if document.source_kind != "conversation":
        return document
    updates: dict[str, object] = {"origin_ref": ()}
    if isinstance(document, KnowledgeDocument):
        updates["citation"] = ""
    return document.model_copy(update=updates)


def _service(request: Request) -> KnowledgeIndexingService:
    service = getattr(request.app.state, "knowledge_service", None)
    if not isinstance(service, KnowledgeIndexingService):
        raise KnowledgeUnavailable
    return service


async def _grant(
    request: Request,
    owner_id: UUID,
    character_id: UUID | None = None,
    scope_mode: ScopeMode = "active_context",
    areas: tuple[MemoryArea, ...] | None = None,
) -> ScopedSearchGrant:
    characters = getattr(request.app.state, "characters", None)
    verified_id = None
    if character_id is not None:
        if characters is None:
            raise KnowledgeMissing
        try:
            verified_id = (await characters.get(owner_id, character_id)).id
        except ChatMissing as exc:
            raise KnowledgeMissing from exc
    elif characters is not None and scope_mode != "shared_only":
        try:
            verified_id = (await characters.active(owner_id)).id
        except ChatMissing, CharacterConflict:
            pass
    return ScopedSearchGrant.for_context(owner_id, verified_id, areas, scope_mode)


async def _check_document(
    service: KnowledgeIndexingService, grant: ScopedSearchGrant, document_id: UUID
) -> None:
    row = await service.store.get_document(grant.owner_id, document_id)
    if row.area not in grant.allowed_areas or (
        row.scope_kind == "character" and row.character_id != grant.active_character_id
    ):
        raise KnowledgeMissing


async def _index_state(
    service: KnowledgeIndexingService, grant: ScopedSearchGrant
) -> tuple[EmbeddingSpace | None, IndexLagStatus]:
    space = await service.store.get_active_space(grant.owner_id)
    return space, await service.store.get_index_lag(grant, space.id if space else None)


async def _require_target(
    service: KnowledgeIndexingService, owner_id: UUID, target_id: UUID
) -> None:
    if not any(
        target.id == target_id for target in await service.store.list_targets(owner_id)
    ):
        raise KnowledgeMissing


def _error_handler(status: int, code: str, message_key: str):
    async def handle(request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            {
                "code": code,
                "message": translate_server_message(
                    message_key, current_locale(request.app)
                ),
                "trace_id": str(request.state.trace_id),
            },
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )

    return handle


def install_knowledge(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    router = APIRouter(prefix="/api/v1/knowledge")
    owner = Depends(authorize)
    service_dep = Depends(_service)

    @router.post("/documents", status_code=201)
    async def create_document(
        request: Request,
        body: DocumentCreate,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> IndexedDocument:
        if body.temporary:
            raise TemporaryConversationForbidden
        grant = await _grant(request, owner_id, body.character_id)
        data = KnowledgeDocumentInput.model_validate(
            body.model_dump(exclude={"temporary"})
        )
        if data.scope_kind == "character":
            if grant.active_character_id is None:
                raise KnowledgeAccessDenied
            data = data.model_copy(update={"character_id": grant.active_character_id})
        document = await service.create_document(owner_id, data)
        space, lag = await _index_state(service, grant)
        return IndexedDocument(
            document=_public_document(document), index_lag=lag, index_state=space
        )

    @router.get("/documents")
    async def list_documents(
        request: Request,
        area: MemoryArea | None = None,
        scope_mode: ScopeMode = "active_context",
        character_id: UUID | None = None,
        target_id: UUID | None = None,
        include_expired: bool = False,
        limit: int = Query(default=50, ge=1, le=200),
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> Page[KnowledgeDocumentSummary]:
        grant = await _grant(
            request, owner_id, character_id, scope_mode, (area,) if area else None
        )
        rows = await service.store.list_documents(
            grant, include_expired=include_expired
        )
        items = (
            _public_document(
                KnowledgeDocumentSummary.model_validate(
                    row.model_dump(include=set(KnowledgeDocumentSummary.model_fields))
                )
            )
            for row in rows
            if target_id is None or target_id in row.target_ids
        )
        return Page(items=tuple(islice(items, limit)))

    @router.get("/documents/{document_id}")
    async def get_document(
        request: Request,
        document_id: UUID,
        character_id: UUID | None = None,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> DocumentDetail:
        grant = await _grant(request, owner_id, character_id)
        await _check_document(service, grant, document_id)
        document = _public_document(await service.get_document(owner_id, document_id))
        conflicts = await service.store.list_conflicts_for_documents(
            grant, (document_id,)
        )
        targets = (
            await service.store.get_targets_for_documents(grant, (document_id,))
        ).get(document_id, ())
        edges = await service.store.list_dependencies_for_targets(
            owner_id, (target.id for target in targets)
        )
        return DocumentDetail(
            document=document,
            provenance=ProvenanceRecord(
                source_kind=document.source_kind,
                citation=document.citation,
                source_time=document.source_time,
                updated_at=document.updated_at,
                expires_at=document.expires_at,
                confidence=document.confidence,
                source_ids=(document.id, *document.origin_ref, *document.target_ids),
            ),
            conflicts=conflicts,
            targets=tuple(
                TargetProvenance(
                    target=target,
                    depends_on=tuple(
                        edge for edge in edges if edge.from_target_id == target.id
                    ),
                    depended_by=tuple(
                        edge for edge in edges if edge.to_target_id == target.id
                    ),
                )
                for target in targets
            ),
        )

    @router.patch("/documents/{document_id}")
    async def update_document(
        request: Request,
        document_id: UUID,
        body: DocumentPatch,
        character_id: UUID | None = None,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> KnowledgeDocument:
        grant = await _grant(request, owner_id, character_id)
        await _check_document(service, grant, document_id)
        return _public_document(
            await service.update_document(owner_id, document_id, body)
        )

    @router.delete("/documents/{document_id}")
    async def delete_document(
        request: Request,
        document_id: UUID,
        character_id: UUID | None = None,
        expected_version: int | None = Query(default=None, ge=1),
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> KnowledgeTombstone:
        grant = await _grant(request, owner_id, character_id)
        await _check_document(service, grant, document_id)
        return await service.delete_document(owner_id, document_id, expected_version)

    @router.post("/documents/{document_id}/conflicts", status_code=201)
    async def create_conflict(
        request: Request,
        document_id: UUID,
        body: ConflictInput,
        character_id: UUID | None = None,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> KnowledgeConflictLink:
        grant = await _grant(request, owner_id, character_id)
        await _check_document(service, grant, document_id)
        await _check_document(service, grant, body.to_document_id)
        return await service.store.upsert_conflict_link(
            KnowledgeConflictLink(
                owner_id=owner_id, from_document_id=document_id, **body.model_dump()
            )
        )

    @router.get("/documents/{document_id}/conflicts")
    async def list_conflicts(
        request: Request,
        document_id: UUID,
        character_id: UUID | None = None,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> Page[KnowledgeConflictLink]:
        grant = await _grant(request, owner_id, character_id)
        await _check_document(service, grant, document_id)
        return Page(
            items=await service.store.list_conflicts_for_documents(
                grant, (document_id,)
            )
        )

    @router.post("/search")
    async def search(
        request: Request,
        body: SearchInput,
        owner_id: UUID = owner,
    ) -> HybridSearchResult:
        grant = await _grant(
            request, owner_id, body.character_id, body.scope_mode, body.areas
        )
        if body.document_ids is not None:
            requested = frozenset(body.document_ids)
            grant = replace(
                grant,
                allowed_document_ids=(
                    requested
                    if grant.allowed_document_ids is None
                    else grant.allowed_document_ids.intersection(requested)
                ),
            )
        engine = getattr(request.app.state, "hybrid_search", None)
        if not isinstance(engine, HybridSearchEngine):
            raise KnowledgeUnavailable
        return await engine.search(
            grant,
            HybridSearchQuery(
                text=body.query,
                max_results=body.max_results,
                max_token_budget=body.max_token_budget,
            ),
        )

    @router.get("/index-status")
    async def index_status(
        request: Request,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> IndexLagStatus:
        _, lag = await _index_state(service, await _grant(request, owner_id))
        return lag

    @router.post("/embedding-spaces/reindex")
    async def reindex(
        request: Request,
        body: ReindexInput,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> EmbeddingSpace:
        resolver: EmbeddingProviderResolver | None = getattr(
            request.app.state, "embedding_provider_resolver", None
        )
        provider = (
            await resolver(owner_id, body.dimensions, None)
            if resolver is not None
            else service.embedding_provider
        )
        if provider is None:
            raise KnowledgeUnavailable
        capability = provider.capabilities()
        if (
            capability.dimensions != body.dimensions
            and not capability.supports_dimensions_param
        ):
            raise EmbeddingDimensionMismatchError
        result = await service.reindex_and_switch_space(
            owner_id,
            capability.provider_id,
            capability.model,
            body.dimensions,
            provider,
            body.metric,
            raise_dimension_mismatch=True,
        )
        if result.state != "active":
            raise EmbeddingSpaceSwitchError
        return result

    @router.get("/targets")
    async def list_targets(
        owner_id: UUID = owner, service: KnowledgeIndexingService = service_dep
    ) -> Page[TargetRecord]:
        return Page(items=await service.store.list_targets(owner_id))

    @router.post("/targets", status_code=201)
    async def create_target(
        body: TargetInput,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> TargetRecord:
        return await service.store.create_target(owner_id, body)

    @router.delete("/targets/{target_id}")
    async def delete_target(
        target_id: UUID,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> KnowledgeTombstone:
        return await service.store.delete_target(owner_id, target_id)

    @router.post("/targets/{target_id}/dependencies", status_code=201)
    async def create_dependency(
        target_id: UUID,
        body: DependencyInput,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> TargetDependency:
        if target_id == body.to_target_id:
            raise KnowledgeValidationError
        return await service.store.create_target_dependency(
            owner_id,
            TargetDependencyInput(from_target_id=target_id, **body.model_dump()),
        )

    @router.get("/targets/{target_id}/dependencies")
    async def list_dependencies(
        target_id: UUID,
        owner_id: UUID = owner,
        service: KnowledgeIndexingService = service_dep,
    ) -> Page[TargetDependency]:
        await _require_target(service, owner_id, target_id)
        return Page(
            items=await service.store.list_dependencies_for_targets(
                owner_id, (target_id,)
            )
        )

    app.include_router(router)
    for exc, status, code, message_key in (
        (KnowledgeMissing, 404, "knowledge_missing", "knowledge.not_found"),
        (
            KnowledgeConflict,
            409,
            "knowledge_conflict",
            "knowledge.conflict",
        ),
        (
            KnowledgeAccessDenied,
            403,
            "knowledge_access_denied",
            "knowledge.forbidden",
        ),
        (
            KnowledgeValidationError,
            422,
            "knowledge_invalid",
            "knowledge.invalid_input",
        ),
        (
            TemporaryConversationForbidden,
            422,
            "temporary_conversation_forbidden",
            "knowledge.ephemeral_disallowed",
        ),
        (
            EmbeddingSpaceSwitchError,
            409,
            "embedding_space_switch_failed",
            "knowledge.index_switch_failed",
        ),
        (
            EmbeddingDimensionMismatchError,
            422,
            "embedding_dimension_mismatch",
            "knowledge.invalid_dimension",
        ),
        (
            EmbeddingProviderError,
            503,
            "embedding_unavailable",
            "knowledge.embedding_unavailable",
        ),
        (
            KnowledgeUnavailable,
            503,
            "knowledge_unavailable",
            "knowledge.service_unavailable",
        ),
    ):
        app.add_exception_handler(exc, _error_handler(status, code, message_key))
