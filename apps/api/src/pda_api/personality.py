from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pda_api.server_locale import current_locale
from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    InMemoryEmotionStore,
)
from pda_memory import (
    BasePersonalityVersion,
    CalibrationEmotionDelta,
    CalibrationService,
    NeutralCalibrationRecord,
    NeutralCalibrationRequest,
    PersonalityConflict,
    PersonalityEngine,
    PersonalityState,
    PersonalityTraits,
    PersonalityUnavailable,
    PersonalityVersion,
)
from pda_persistence.i18n import translate_server_message


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TraitsUpdateInput(_Input):
    expected_version: int = Field(ge=1)
    traits: PersonalityTraits
    reason: str = Field(default="", max_length=500)


class RestoreInput(_Input):
    expected_version: int = Field(ge=1)


class TraitHistoryPage(_Input):
    items: list[PersonalityVersion]


class BaseHistoryPage(_Input):
    items: list[BasePersonalityVersion]


class CalibrationPage(_Input):
    items: list[NeutralCalibrationRecord]


def install_personality(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def engine(request: Request) -> PersonalityEngine:
        value = getattr(request.app.state, "personality", None)
        if not isinstance(value, PersonalityEngine):
            raise PersonalityUnavailable
        return value

    async def _neutral_caller(request: Request, owner_id: UUID):
        override = getattr(request.app.state, "neutral_caller", None)
        if callable(override):
            return override
        provider_store = getattr(request.app.state, "providers_store", None)
        settings = getattr(request.app.state, "providers_settings", None)
        if provider_store is None or settings is None:
            raise PersonalityUnavailable
        from pda_agent_runtime.neutral_calibration import NeutralCalibrationCaller
        from pda_worker.runtime import build_router_from_provider_store

        async def call(prompt: str) -> str:
            router = await build_router_from_provider_store(
                provider_store,
                owner_id,
                slot_root=settings.slot_root,
                transport=getattr(request.app.state, "providers_transport", None),
                initialize_missing_slots=True,
            )
            return await NeutralCalibrationCaller(router)(prompt)

        return call

    async def _apply_emotion(
        request: Request,
        owner_id: UUID,
        character_id: UUID,
        event_id: UUID,
        delta: CalibrationEmotionDelta,
        reason: str,
    ) -> str:
        service = engine(request)
        state = await service.current(owner_id, character_id)
        emotion = getattr(request.app.state, "emotion", None)
        if not isinstance(emotion, EmotionEngine):
            emotion = EmotionEngine(InMemoryEmotionStore(persona_id=state.persona_id))
            request.app.state.emotion = emotion
        outcome = await emotion.apply(
            state.persona_id,
            event_id,
            EmotionProposal(
                delta=EmotionDelta(
                    valence=delta.valence,
                    arousal=delta.arousal,
                    dominance=delta.dominance,
                    energy=delta.energy,
                    affection=delta.affection,
                    familiarity=delta.familiarity,
                ),
                reason=reason[:200],
            ),
            source="neutral_calibration",
            context_ref=event_id,
            trace_id=getattr(request.state, "trace_id", None),
        )
        return outcome.reason

    @app.get("/api/v1/characters/{character_id}/personality/traits")
    async def traits(
        request: Request,
        character_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> PersonalityState:
        return await engine(request).current(owner_id, character_id)

    @app.patch("/api/v1/characters/{character_id}/personality/traits")
    async def update_traits(
        request: Request,
        character_id: UUID,
        body: TraitsUpdateInput,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> PersonalityState:
        return await engine(request).edit(
            owner_id,
            character_id,
            body.expected_version,
            body.traits,
            reason=body.reason,
        )

    @app.get("/api/v1/characters/{character_id}/personality/traits/history")
    async def trait_history(
        request: Request,
        character_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> TraitHistoryPage:
        return TraitHistoryPage(
            items=await engine(request).history(owner_id, character_id)
        )

    @app.post(
        "/api/v1/characters/{character_id}/personality/traits/history/{version}/restore"
    )
    async def restore_traits(
        request: Request,
        character_id: UUID,
        version: int,
        body: RestoreInput,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> PersonalityState:
        return await engine(request).restore(
            owner_id,
            character_id,
            version,
            body.expected_version,
        )

    @app.get("/api/v1/characters/{character_id}/personality/base/history")
    async def base_history(
        request: Request,
        character_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> BaseHistoryPage:
        return BaseHistoryPage(
            items=await engine(request).base_history(owner_id, character_id)
        )

    @app.post(
        "/api/v1/characters/{character_id}/personality/base/history/{version}/restore"
    )
    async def restore_base(
        request: Request,
        character_id: UUID,
        version: int,
        body: RestoreInput,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> BasePersonalityVersion:
        from datetime import UTC, datetime

        return await engine(request).restore_base(
            owner_id,
            character_id,
            version,
            body.expected_version,
            trace_id=request.state.trace_id,
            now=datetime.now(UTC),
        )

    @app.post("/api/v1/characters/{character_id}/personality/calibrate")
    async def calibrate(
        request: Request,
        character_id: UUID,
        body: NeutralCalibrationRequest,
        owner_id: Annotated[UUID, Depends(authorize)],
        idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
    ):
        service_engine = engine(request)
        caller = await _neutral_caller(request, owner_id)

        async def apply_emotion(
            event_id: UUID, delta: CalibrationEmotionDelta, reason: str
        ) -> str:
            return await _apply_emotion(
                request, owner_id, character_id, event_id, delta, reason
            )

        service = CalibrationService(
            service_engine.store,
            caller,
            emotion=apply_emotion,
        )
        record = await service.calibrate(
            owner_id,
            character_id,
            body,
            idempotency_key=idempotency_key,
        )
        locale = current_locale(request.app)
        if record.status == "running":
            return JSONResponse(
                status_code=409,
                content={
                    "code": "calibration_in_progress",
                    "message": translate_server_message(
                        "personality.calibration_in_progress", locale
                    ),
                    "trace_id": str(request.state.trace_id),
                    "calibration": record.model_dump(mode="json"),
                },
            )
        if record.status == "failed":
            return JSONResponse(
                status_code=409,
                content={
                    "code": record.error_code or "calibration_failed",
                    "message": translate_server_message(
                        "personality.calibration_failed", locale
                    ),
                    "trace_id": str(request.state.trace_id),
                    "calibration": record.model_dump(mode="json"),
                },
            )
        return record

    @app.get("/api/v1/characters/{character_id}/personality/calibrations")
    async def calibrations(
        request: Request,
        character_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> CalibrationPage:
        service = engine(request)
        records = await service.store.calibrations(owner_id, character_id)
        return CalibrationPage(items=records)

    @app.exception_handler(PersonalityConflict)
    async def conflict(request: Request, exc: PersonalityConflict):
        locale = current_locale(request.app)
        return JSONResponse(
            status_code=409,
            content={
                "code": str(exc) or "personality_version_conflict",
                "message": translate_server_message("personality.conflict", locale),
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(PersonalityUnavailable)
    async def unavailable(request: Request, exc: PersonalityUnavailable):
        locale = current_locale(request.app)
        return JSONResponse(
            status_code=503,
            content={
                "code": "personality_storage_unavailable",
                "message": translate_server_message(
                    "personality.storage_unavailable", locale
                ),
                "trace_id": str(request.state.trace_id),
            },
        )
