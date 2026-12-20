"""Authenticated server-side Provider management, capability testing, and slot recovery API."""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import httpx2
from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, StringConstraints
from starlette.exceptions import HTTPException

from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_persistence.providers import (
    ProviderAdapterType,
    ProviderCapabilityView,
    ProviderConflict,
    ProviderCreateRecord,
    ProviderKind,
    ProviderNotFound,
    ProviderRepository,
    ProviderUnavailable,
    ProviderUpdateRecord,
    ProviderView,
    SlotStatusView,
    TestStatus,
    UsagePolicyConfig,
    UsageSummary,
)
from pda_providers.llm import (
    LLMAuthenticationError,
    LLMEndpointBlocked,
    LLMProviderError,
    LLMRateLimited,
    LLMTimeout,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
    validate_provider_endpoint,
)

type OwnerAuthorize = Callable[[Request], Awaitable[UUID]]
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProviderAPISettings:
    allowed_local_hosts: tuple[str, ...] = ()
    slot_root: Path | None = None


class ProviderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ProviderKind
    provider_key: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[a-zA-Z0-9._-]+$",
        ),
    ]
    adapter_type: ProviderAdapterType = "openai_compatible"
    endpoint: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
    ]
    model_or_voice: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None
    ) = None
    api_key: Annotated[str, Field(max_length=1024)] | None = None
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat = 60.0
    is_default: bool = False
    enabled: bool = True
    allow_fallback: bool = False
    fallback_order: Annotated[int, Field(ge=0, le=100)] = 0
    usage_policy: UsagePolicyConfig = Field(default_factory=UsagePolicyConfig)


class ProviderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
        ]
        | None
    ) = None
    model_or_voice: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None
    ) = None
    clear_model: bool = False
    api_key: Annotated[str, Field(max_length=1024)] | None = None
    clear_secret: bool = False
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat | None = None
    is_default: bool | None = None
    enabled: bool | None = None
    allow_fallback: bool | None = None
    fallback_order: Annotated[int, Field(ge=0, le=100)] | None = None
    usage_policy: UsagePolicyConfig | None = None


class ProviderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProviderView]
    personal_single_slot_enforced: Literal[True] = True
    allowed_local_hosts: list[str]


class ProviderTestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: UUID
    status: TestStatus
    models: list[str]
    supports_streaming: bool
    supports_remote_cancel: bool
    supports_usage_reporting: bool
    latency_ms: int
    error_code: str | None = None
    tested_at: datetime


class SlotReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    expected_epoch: Annotated[int, Field(ge=1)]
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)
    ]


def _error_response(
    request: Request, status: int, code: str, message: str
) -> JSONResponse:
    return JSONResponse(
        {
            "code": code,
            "message": message,
            "trace_id": str(request.state.trace_id),
        },
        status_code=status,
    )


def install_providers(
    app: FastAPI,
    *,
    authorize: OwnerAuthorize | None = None,
    origin: str | None = None,
    store: ProviderRepository | None = None,
    settings: ProviderAPISettings | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> None:
    cfg = settings or ProviderAPISettings()
    app.state.providers_store = store
    app.state.providers_settings = cfg
    app.state.providers_transport = transport

    def _repo(request: Request) -> ProviderRepository:
        repo = getattr(request.app.state, "providers_store", None)
        if repo is None:
            raise ProviderUnavailable("Provider store is not configured")
        return repo

    def _settings(request: Request) -> ProviderAPISettings:
        current = getattr(request.app.state, "providers_settings", None)
        return current if isinstance(current, ProviderAPISettings) else cfg

    def _transport(request: Request) -> httpx2.AsyncBaseTransport | None:
        return getattr(request.app.state, "providers_transport", None)

    async def owner(request: Request) -> UUID:
        if authorize is not None:
            owner_id = await authorize(request)
            if request.method != "GET" and (
                origin is None or request.headers.get("origin") != origin
            ):
                raise HTTPException(403)
            return owner_id
        auth = getattr(app.state, "auth", None)
        if auth is None:
            raise HTTPException(401)
        owner_id = await auth.authorize(request)
        if request.method not in ("GET", "HEAD") and auth.settings.mode == "enforce":
            async with auth.transaction() as tx:
                session = auth.session(tx.state, request, time.time())
                auth.csrf(session, request)
        return owner_id

    Owner = Annotated[UUID, Depends(owner)]

    @app.exception_handler(ProviderNotFound)
    async def handle_not_found(
        request: Request, _exc: ProviderNotFound
    ) -> JSONResponse:
        return _error_response(
            request, 404, "provider_not_found", "등록된 Provider를 찾을 수 없습니다."
        )

    @app.exception_handler(ProviderConflict)
    async def handle_conflict(request: Request, exc: ProviderConflict) -> JSONResponse:
        message = (
            "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다."
            if exc.code == "duplicate_key_scope"
            else "이미 등록된 Provider 식별자입니다."
        )
        return _error_response(request, 409, exc.code, message)

    @app.exception_handler(ProviderUnavailable)
    async def handle_unavailable(
        request: Request, _exc: ProviderUnavailable
    ) -> JSONResponse:
        return _error_response(
            request,
            503,
            "provider_store_unavailable",
            "Provider 저장소에 연결할 수 없습니다.",
        )

    @app.exception_handler(LLMEndpointBlocked)
    async def handle_endpoint_blocked(
        request: Request, _exc: LLMEndpointBlocked
    ) -> JSONResponse:
        return _error_response(
            request,
            422,
            "endpoint_blocked",
            "보안 정책상 허용되지 않는 엔드포인트 주소입니다. HTTPS 또는 서버 allowlist 호스트만 사용할 수 있습니다.",
        )

    @app.exception_handler(LLMSlotUnavailable)
    async def handle_slot_unavailable(
        request: Request, _exc: LLMSlotUnavailable
    ) -> JSONResponse:
        return _error_response(
            request,
            409,
            "slot_release_rejected",
            "슬롯이 활성 프로세스에 의해 점유 중이거나 요청 ID·epoch가 일치하지 않습니다.",
        )

    @app.get("/api/v1/providers")
    async def list_providers(request: Request, owner_id: Owner) -> ProviderListResponse:
        items = await _repo(request).list_providers(owner_id)
        return ProviderListResponse(
            items=items,
            allowed_local_hosts=list(_settings(request).allowed_local_hosts),
        )

    @app.get("/api/v1/providers/usage")
    async def get_usage(
        request: Request,
        owner_id: Owner,
        provider_id: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> UsageSummary:
        return await _repo(request).usage_summary(
            owner_id, provider_id=provider_id, limit=limit
        )

    @app.post("/api/v1/providers", status_code=201)
    async def create_provider(
        request: Request, body: ProviderCreateRequest, owner_id: Owner
    ) -> ProviderView:
        allowed = frozenset(_settings(request).allowed_local_hosts)
        normalized_endpoint = validate_provider_endpoint(
            body.endpoint, allowed_local_hosts=allowed
        )
        secret_clean = body.api_key.strip() if body.api_key else None
        key_scope_hash = (
            compute_key_scope_hash(normalized_endpoint, secret_clean)
            if body.kind == "llm"
            else None
        )
        created = await _repo(request).create_provider(
            owner_id,
            ProviderCreateRecord(
                kind=body.kind,
                provider_key=body.provider_key,
                adapter_type=body.adapter_type,
                endpoint=normalized_endpoint,
                model_or_voice=body.model_or_voice or None,
                api_key=secret_clean,
                key_scope_hash=key_scope_hash,
                timeout_seconds=body.timeout_seconds,
                is_default=body.is_default,
                enabled=body.enabled,
                allow_fallback=body.allow_fallback,
                fallback_order=body.fallback_order,
                usage_policy=body.usage_policy,
            ),
        )
        logger.info(
            "provider_created provider_id=%s kind=%s adapter=%s trace_id=%s",
            created.id,
            created.kind,
            created.adapter_type,
            request.state.trace_id,
        )
        return created

    @app.patch("/api/v1/providers/{provider_id}")
    async def update_provider(
        request: Request,
        provider_id: UUID,
        body: ProviderUpdateRequest,
        owner_id: Owner,
    ) -> ProviderView:
        repo = _repo(request)
        existing = await repo.get_provider(owner_id, provider_id)
        allowed = frozenset(_settings(request).allowed_local_hosts)
        normalized_endpoint = (
            validate_provider_endpoint(body.endpoint, allowed_local_hosts=allowed)
            if body.endpoint is not None
            else existing.endpoint
        )
        update_scope = False
        new_scope: str | None = None
        if existing.kind == "llm" and (
            body.endpoint is not None or body.api_key is not None or body.clear_secret
        ):
            update_scope = True
            if body.clear_secret:
                effective_secret = None
            elif body.api_key is not None:
                effective_secret = body.api_key.strip() or None
            else:
                effective_secret = await repo.read_secret(owner_id, provider_id)
            new_scope = compute_key_scope_hash(normalized_endpoint, effective_secret)

        updated = await repo.update_provider(
            owner_id,
            provider_id,
            ProviderUpdateRecord(
                endpoint=normalized_endpoint if body.endpoint is not None else None,
                model_or_voice=body.model_or_voice,
                clear_model=body.clear_model,
                api_key=body.api_key,
                clear_secret=body.clear_secret,
                key_scope_hash=new_scope,
                update_key_scope_hash=update_scope,
                timeout_seconds=body.timeout_seconds,
                is_default=body.is_default,
                enabled=body.enabled,
                allow_fallback=body.allow_fallback,
                fallback_order=body.fallback_order,
                usage_policy=body.usage_policy,
            ),
        )
        logger.info(
            "provider_updated provider_id=%s policy_version=%s trace_id=%s",
            updated.id,
            updated.policy_version,
            request.state.trace_id,
        )
        return updated

    @app.delete("/api/v1/providers/{provider_id}", status_code=204)
    async def delete_provider(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> Response:
        await _repo(request).delete_provider(owner_id, provider_id)
        logger.info(
            "provider_deleted provider_id=%s trace_id=%s",
            provider_id,
            request.state.trace_id,
        )
        return Response(status_code=204)

    @app.post("/api/v1/providers/{provider_id}/test")
    async def test_provider(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> ProviderTestResponse:
        repo = _repo(request)
        item = await repo.get_provider(owner_id, provider_id)
        started = time.monotonic()
        tested_at = datetime.now(UTC)

        if item.kind != "llm" or item.adapter_type == "unimplemented":
            latency = int((time.monotonic() - started) * 1000)
            capability = ProviderCapabilityView(
                text_models=[],
                supports_streaming=False,
                supports_remote_cancel=False,
                supports_usage_reporting=False,
                last_tested_at=tested_at,
                last_test_status="unsupported",
                last_test_error_code="adapter_not_implemented",
                last_test_latency_ms=latency,
            )
            await repo.update_capability(owner_id, provider_id, capability)
            return ProviderTestResponse(
                provider_id=provider_id,
                status="unsupported",
                models=[],
                supports_streaming=False,
                supports_remote_cancel=False,
                supports_usage_reporting=False,
                latency_ms=latency,
                error_code="adapter_not_implemented",
                tested_at=tested_at,
            )

        status: TestStatus = "ok"
        error_code: str | None = None
        models: list[str] = []
        supports_streaming = False
        supports_remote_cancel = False
        supports_usage_reporting = False

        try:
            if item.adapter_type == "mock":
                mock_provider = MockLLMProvider(
                    model=item.model_or_voice or "mock-text", deltas=("ok",)
                )
                caps = await mock_provider.capabilities()
            else:
                secret = await repo.read_secret(owner_id, provider_id)
                allowed = frozenset(_settings(request).allowed_local_hosts)
                adapter = OpenAICompatibleLLMProvider(
                    OpenAICompatibleConfig(
                        base_url=item.endpoint,
                        timeout_seconds=min(item.timeout_seconds, 15.0),
                        connect_timeout_seconds=min(item.timeout_seconds, 10.0),
                        allowed_local_hosts=allowed,
                    ),
                    api_key_supplier=lambda s=secret: s,
                    transport=_transport(request),
                )
                caps = await adapter.capabilities()
            models = sorted(caps.text_models)
            supports_streaming = caps.supports_streaming
            supports_remote_cancel = caps.supports_remote_cancel
            supports_usage_reporting = caps.supports_usage_reporting
        except LLMAuthenticationError:
            status, error_code = "error", "auth_failed"
        except LLMRateLimited:
            status, error_code = "error", "rate_limited"
        except LLMTimeout:
            status, error_code = "error", "timeout"
        except LLMEndpointBlocked:
            status, error_code = "error", "endpoint_blocked"
        except LLMProviderError:
            status, error_code = "error", "connection_failed"

        latency = int((time.monotonic() - started) * 1000)
        capability = ProviderCapabilityView(
            text_models=models,
            supports_streaming=supports_streaming,
            supports_remote_cancel=supports_remote_cancel,
            supports_usage_reporting=supports_usage_reporting,
            last_tested_at=tested_at,
            last_test_status=status,
            last_test_error_code=error_code,
            last_test_latency_ms=latency,
        )
        await repo.update_capability(owner_id, provider_id, capability)
        logger.info(
            "provider_tested provider_id=%s status=%s models=%d error_code=%s latency_ms=%d trace_id=%s",
            provider_id,
            status,
            len(models),
            error_code,
            latency,
            request.state.trace_id,
        )
        return ProviderTestResponse(
            provider_id=provider_id,
            status=status,
            models=models,
            supports_streaming=supports_streaming,
            supports_remote_cancel=supports_remote_cancel,
            supports_usage_reporting=supports_usage_reporting,
            latency_ms=latency,
            error_code=error_code,
            tested_at=tested_at,
        )

    def _slot_dir(request: Request, provider_id: UUID) -> Path | None:
        root = _settings(request).slot_root
        if root is None:
            return None
        return root / str(provider_id)

    @app.get("/api/v1/providers/{provider_id}/slot")
    async def get_slot_status(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> SlotStatusView:
        await _repo(request).get_provider(owner_id, provider_id)
        directory = _slot_dir(request, provider_id)
        if directory is None or not (directory / "slot.sqlite3").is_file():
            return SlotStatusView(
                provider_id=provider_id,
                lifecycle_state="uninitialized",
            )
        try:
            state = LLMSlotStore(directory, subscription_id=provider_id).state()
        except LLMSlotUnavailable:
            return SlotStatusView(
                provider_id=provider_id,
                lifecycle_state="uninitialized",
            )
        return SlotStatusView(
            provider_id=provider_id,
            lifecycle_state=state.lifecycle_state,
            request_id=state.request_id,
            owner_epoch=state.owner_epoch,
            unknown_reason=state.unknown_reason,
            started_at=state.started_at,
            updated_at=state.updated_at,
        )

    @app.post("/api/v1/providers/{provider_id}/slot/release")
    async def release_slot(
        request: Request,
        provider_id: UUID,
        body: SlotReleaseRequest,
        owner_id: Owner,
    ) -> SlotStatusView:
        await _repo(request).get_provider(owner_id, provider_id)
        directory = _slot_dir(request, provider_id)
        if directory is None or not (directory / "slot.sqlite3").is_file():
            raise LLMSlotUnavailable("Slot store is uninitialized")
        released = LLMSlotStore(
            directory, subscription_id=provider_id
        ).operator_release(
            body.request_id,
            expected_epoch=body.expected_epoch,
            reason=body.reason,
        )
        logger.warning(
            "provider_slot_operator_released provider_id=%s request_id=%s new_epoch=%d trace_id=%s",
            provider_id,
            body.request_id,
            released.owner_epoch,
            request.state.trace_id,
        )
        return SlotStatusView(
            provider_id=provider_id,
            lifecycle_state=released.lifecycle_state,
            request_id=released.request_id,
            owner_epoch=released.owner_epoch,
            unknown_reason=released.unknown_reason,
            started_at=released.started_at,
            updated_at=released.updated_at,
        )
