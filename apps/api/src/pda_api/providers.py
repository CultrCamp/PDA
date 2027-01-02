"""Thin FastAPI routes for server-side unified AI Provider sources (route -> auth -> service)."""

import logging
import traceback
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

import httpx2
from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    StringConstraints,
    model_validator,
)
from starlette.exceptions import HTTPException

from pda_agent_runtime.llm_slot import LLMSlotUnavailable
from pda_api.decision_runtime import DecisionProviderRuntime
from pda_api.provider_service import (
    ProviderAPISettings,
    ProviderService,
    ProviderValidationError,
)
from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_persistence.i18n import translate_server_message
from pda_persistence.providers import (
    IMPLEMENTED_CAPABILITIES,
    AICapability,
    DecisionProviderOptions,
    ProviderAdapterType,
    ProviderCapability,
    ProviderCapabilitySettings,
    ProviderConflict,
    ProviderNotFound,
    ProviderQueueSettings,
    ProviderRepository,
    ProviderSpeechOptions,
    ProviderUnavailable,
    ProviderView,
    SlotStatusView,
    TestStatus,
    UsagePolicyConfig,
    UsageSummary,
    is_decision_adapter_type,
)
from pda_providers.llm import LLMEndpointBlocked

type OwnerAuthorize = Callable[[Request], Awaitable[UUID]]

logger = logging.getLogger(__name__)


def _default_capabilities() -> list[ProviderCapability]:
    return ["llm"]


class ProviderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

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
    capabilities: (
        Annotated[list[ProviderCapability], Field(min_length=1, max_length=5)] | None
    ) = None
    capability_models: dict[
        ProviderCapability,
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)],
    ] = Field(default_factory=dict)
    api_key: Annotated[str, Field(max_length=1024)] | None = None
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat = 60.0
    is_default: bool = False
    enabled: bool = True
    allow_fallback: bool = False
    fallback_order: Annotated[int, Field(ge=0, le=100)] = 0
    speech_options: ProviderSpeechOptions = Field(default_factory=ProviderSpeechOptions)
    queue: ProviderQueueSettings = Field(default_factory=ProviderQueueSettings)
    usage_policy: UsagePolicyConfig = Field(default_factory=UsagePolicyConfig)
    decision_options: DecisionProviderOptions | None = None

    @model_validator(mode="after")
    def _resolve_decision_fields(self) -> ProviderCreateRequest:
        is_decision = is_decision_adapter_type(self.adapter_type)
        if self.capabilities is None:
            self.capabilities = ["decision"] if is_decision else _default_capabilities()
        if is_decision:
            if self.capabilities != ["decision"]:
                raise ValueError(
                    "Decision Provider requires only the decision capability"
                )
        elif "decision" in self.capabilities:
            raise ValueError(
                "decision capability requires a decision provider adapter type"
            )
        if not is_decision and self.decision_options is not None:
            raise ValueError("decision_options are only valid for decision providers")
        return self


class ProviderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability_settings: ProviderCapabilitySettings | None = None

    endpoint: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
        ]
        | None
    ) = None
    capabilities: (
        Annotated[list[ProviderCapability], Field(min_length=1, max_length=5)] | None
    ) = None
    capability_models: (
        dict[
            ProviderCapability,
            Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)],
        ]
        | None
    ) = None
    api_key: Annotated[str, Field(max_length=1024)] | None = None
    clear_secret: bool = False
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat | None = None
    is_default: bool | None = None
    enabled: bool | None = None
    allow_fallback: bool | None = None
    fallback_order: Annotated[int, Field(ge=0, le=100)] | None = None
    speech_options: ProviderSpeechOptions | None = None
    queue: ProviderQueueSettings | None = None
    usage_policy: UsagePolicyConfig | None = None
    decision_options: DecisionProviderOptions | None = None


class ProviderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProviderView]
    personal_single_slot_enforced: Literal[True] = True
    implemented_capabilities: list[AICapability] = Field(
        default_factory=lambda: list(IMPLEMENTED_CAPABILITIES)
    )


class ProviderTestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: UUID
    status: TestStatus
    models: list[str]
    implemented_capabilities: list[AICapability]
    supports_streaming: bool
    supports_remote_cancel: bool
    supports_usage_reporting: bool
    latency_ms: int
    error_code: str | None = None
    tested_at: datetime
    voices: list[str] = Field(default_factory=list)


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
    app.state.decision_runtime = DecisionProviderRuntime(
        transport=transport,
        allow_private_network=cfg.allow_private_network,
    )

    def _service(request: Request) -> ProviderService:
        repo = getattr(request.app.state, "providers_store", None)
        if repo is None:
            raise ProviderUnavailable("Provider store is not configured")
        current_cfg = getattr(request.app.state, "providers_settings", None)
        effective_cfg = (
            current_cfg if isinstance(current_cfg, ProviderAPISettings) else cfg
        )
        return ProviderService(
            repo,
            settings=effective_cfg,
            transport=getattr(request.app.state, "providers_transport", None),
            decision_runtime=getattr(request.app.state, "decision_runtime", None),
            allow_private_network=effective_cfg.allow_private_network,
        )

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
        return await auth.authorize(request)

    Owner = Annotated[UUID, Depends(owner)]

    @app.exception_handler(ProviderNotFound)
    async def handle_not_found(
        request: Request, _exc: ProviderNotFound
    ) -> JSONResponse:
        return _error_response(
            request,
            404,
            "provider_not_found",
            translate_server_message(
                "providers.not_found", current_locale(request.app)
            ),
        )

    @app.exception_handler(ProviderConflict)
    async def handle_conflict(request: Request, exc: ProviderConflict) -> JSONResponse:
        locale = current_locale(request.app)
        if exc.code == "duplicate_key_scope":
            message = translate_server_message("providers.duplicate_key_scope", locale)
        elif exc.code == "provider_disabled":
            message = translate_server_message("providers.provider_disabled", locale)
        else:
            message = translate_server_message("providers.duplicate_key", locale)
        return _error_response(request, 409, exc.code, message)

    @app.exception_handler(ProviderValidationError)
    async def handle_validation(
        request: Request, exc: ProviderValidationError
    ) -> JSONResponse:
        return _error_response(request, 422, exc.code, str(exc))

    @app.exception_handler(ProviderUnavailable)
    async def handle_unavailable(
        request: Request, exc: ProviderUnavailable
    ) -> JSONResponse:
        exception_class, reason = classify_exception(exc)
        logger.error(
            "provider_store_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            request.state.trace_id,
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return _error_response(
            request,
            503,
            "provider_store_unavailable",
            translate_server_message(
                "providers.storage_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(LLMEndpointBlocked)
    async def handle_endpoint_blocked(
        request: Request, exc: LLMEndpointBlocked
    ) -> JSONResponse:
        locale = current_locale(request.app)
        if exc.code == "endpoint_unresolved":
            return _error_response(
                request,
                422,
                "endpoint_unresolved",
                translate_server_message("providers.endpoint_unresolved", locale),
            )
        return _error_response(
            request,
            422,
            "endpoint_blocked",
            translate_server_message("providers.endpoint_blocked", locale),
        )

    @app.exception_handler(LLMSlotUnavailable)
    async def handle_slot_unavailable(
        request: Request, _exc: LLMSlotUnavailable
    ) -> JSONResponse:
        return _error_response(
            request,
            409,
            "slot_release_rejected",
            translate_server_message(
                "providers.slot_release_rejected", current_locale(request.app)
            ),
        )

    @app.get("/api/v1/providers")
    async def list_providers(request: Request, owner_id: Owner) -> ProviderListResponse:
        service = _service(request)
        items = await service.list_providers(owner_id)
        return ProviderListResponse(items=items)

    @app.get("/api/v1/providers/usage")
    async def get_usage(
        request: Request,
        owner_id: Owner,
        provider_id: UUID | None = None,
        before: datetime | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> UsageSummary:
        return await _service(request).usage_summary(
            owner_id, provider_id=provider_id, before=before, limit=limit
        )

    @app.post("/api/v1/providers", status_code=201)
    async def create_provider(
        request: Request, body: ProviderCreateRequest, owner_id: Owner
    ) -> ProviderView:
        from pda_api.voice_providers import invalidate_speech_providers

        created = await _service(request).create_provider(
            owner_id,
            provider_key=body.provider_key,
            adapter_type=body.adapter_type,
            endpoint=body.endpoint,
            capabilities=body.capabilities or [],
            capability_models=body.capability_models,
            api_key=body.api_key,
            timeout_seconds=body.timeout_seconds,
            is_default=body.is_default,
            enabled=body.enabled,
            allow_fallback=body.allow_fallback,
            fallback_order=body.fallback_order,
            speech_options=body.speech_options,
            queue=body.queue,
            usage_policy=body.usage_policy,
            decision_options=body.decision_options,
            trace_id=request.state.trace_id,
            locale=current_locale(request.app),
        )
        invalidate_speech_providers(request.app)
        return created

    @app.patch("/api/v1/providers/{provider_id}")
    async def update_provider(
        request: Request,
        provider_id: UUID,
        body: ProviderUpdateRequest,
        owner_id: Owner,
    ) -> ProviderView:
        from pda_api.voice_providers import invalidate_speech_providers

        updated = await _service(request).update_provider(
            owner_id,
            provider_id,
            capability_settings=body.capability_settings,
            endpoint=body.endpoint,
            capabilities=body.capabilities,
            capability_models=body.capability_models,
            api_key=body.api_key,
            clear_secret=body.clear_secret,
            timeout_seconds=body.timeout_seconds,
            is_default=body.is_default,
            enabled=body.enabled,
            allow_fallback=body.allow_fallback,
            fallback_order=body.fallback_order,
            speech_options=body.speech_options,
            queue=body.queue,
            usage_policy=body.usage_policy,
            decision_options=body.decision_options,
            trace_id=request.state.trace_id,
            locale=current_locale(request.app),
        )
        invalidate_speech_providers(request.app)
        return updated

    @app.delete("/api/v1/providers/{provider_id}", status_code=204)
    async def delete_provider(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> Response:
        from pda_api.voice_providers import invalidate_speech_providers

        await _service(request).delete_provider(
            owner_id, provider_id, trace_id=request.state.trace_id
        )
        invalidate_speech_providers(request.app)
        return Response(status_code=204)

    @app.post("/api/v1/providers/{provider_id}/test")
    async def test_provider(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> ProviderTestResponse:
        from pda_api.voice_providers import invalidate_speech_providers

        result = await _service(request).test_provider(
            owner_id,
            provider_id,
            trace_id=request.state.trace_id,
            locale=current_locale(request.app),
        )
        invalidate_speech_providers(request.app)
        return ProviderTestResponse(
            provider_id=result.provider_id,
            status=result.status,
            models=result.models,
            implemented_capabilities=result.implemented_capabilities,
            supports_streaming=result.supports_streaming,
            supports_remote_cancel=result.supports_remote_cancel,
            supports_usage_reporting=result.supports_usage_reporting,
            latency_ms=result.latency_ms,
            error_code=result.error_code,
            tested_at=result.tested_at,
            voices=result.voices,
        )

    @app.get("/api/v1/providers/{provider_id}/slot")
    async def get_slot_status(
        request: Request, provider_id: UUID, owner_id: Owner
    ) -> SlotStatusView:
        return await _service(request).inspect_slot(owner_id, provider_id)

    @app.post("/api/v1/providers/{provider_id}/slot/release")
    async def release_slot(
        request: Request,
        provider_id: UUID,
        body: SlotReleaseRequest,
        owner_id: Owner,
    ) -> SlotStatusView:
        return await _service(request).operator_release_slot(
            owner_id,
            provider_id,
            request_id=body.request_id,
            expected_epoch=body.expected_epoch,
            reason=body.reason,
            trace_id=request.state.trace_id,
        )
