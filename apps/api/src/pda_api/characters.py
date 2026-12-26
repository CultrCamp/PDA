from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from pda_api.character_activation import CharacterValidationUnavailable
from pda_api.character_card import CharacterCardService, CharacterCardServiceError
from pda_persistence.characters import (
    ActiveCharacterMeta,
    CharacterActivate,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceUpdate,
)
from pda_persistence.chat import ChatUnavailable


class ActiveCharacterView(CharacterBundle):
    active: ActiveCharacterMeta


class CharacterCardFillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_card: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=16000),
    ]


class CharacterCardFillResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tone: str


def install_characters(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def store(request: Request):
        repository = getattr(request.app.state, "characters", None)
        if repository is None:
            raise ChatUnavailable
        return repository

    def card_service(request: Request) -> CharacterCardService:
        service = getattr(request.app.state, "character_card_service", None)
        if not isinstance(service, CharacterCardService):
            raise ChatUnavailable
        return service

    @app.get("/api/v1/characters")
    async def listing(
        request: Request, owner: Annotated[UUID, Depends(authorize)]
    ) -> list[CharacterBundle]:
        return await store(request).list(owner)

    @app.get("/api/v1/characters/active")
    async def active(
        request: Request, owner: Annotated[UUID, Depends(authorize)]
    ) -> ActiveCharacterView:
        state = await store(request).active_state(owner)
        return ActiveCharacterView(**state.character.model_dump(), active=state.active)

    @app.post("/api/v1/characters/card-fill")
    async def fill_character_card(
        request: Request,
        body: CharacterCardFillRequest,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterCardFillResponse:
        result = await card_service(request).fill(
            owner,
            body.character_card,
            request_id=request.state.trace_id,
        )
        return CharacterCardFillResponse(tone=result.tone)

    @app.get("/api/v1/characters/{character_id}")
    async def detail(
        request: Request, character_id: UUID, owner: Annotated[UUID, Depends(authorize)]
    ) -> CharacterBundle:
        return await store(request).get(owner, character_id)

    @app.post("/api/v1/characters/{character_id}/activate")
    async def activate(
        request: Request,
        character_id: UUID,
        body: CharacterActivate,
        owner: Annotated[UUID, Depends(authorize)],
        idempotency_key: Annotated[UUID, Header()],
    ) -> ActiveCharacterView:
        service = getattr(request.app.state, "character_activation_service", None)
        if service is None:
            raise ChatUnavailable
        state = await service.activate(
            owner,
            character_id,
            body,
            idempotency_key=idempotency_key,
            trace_id=request.state.trace_id,
        )
        return ActiveCharacterView(**state.character.model_dump(), active=state.active)

    @app.post("/api/v1/characters", status_code=201)
    async def create(
        request: Request,
        body: CharacterCreate,
        owner: Annotated[UUID, Depends(authorize)],
        idempotency_key: Annotated[UUID, Header()],
    ) -> CharacterBundle:
        result = await store(request).create(
            owner,
            body,
            idempotency_key=idempotency_key,
            trace_id=request.state.trace_id,
        )
        from pda_api.voice_providers import invalidate_speech_providers

        invalidate_speech_providers(app)
        return result

    @app.patch("/api/v1/characters/{character_id}/model")
    async def model(
        request: Request,
        character_id: UUID,
        body: ModelUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterBundle:
        return await store(request).update_model(
            owner, character_id, body, trace_id=request.state.trace_id
        )

    @app.patch("/api/v1/characters/{character_id}/personality")
    async def personality(
        request: Request,
        character_id: UUID,
        body: PersonalityUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterBundle:
        return await store(request).update_personality(
            owner, character_id, body, trace_id=request.state.trace_id
        )

    @app.patch("/api/v1/characters/{character_id}/voice")
    async def voice(
        request: Request,
        character_id: UUID,
        body: VoiceUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterBundle:
        result = await store(request).update_voice(
            owner, character_id, body, trace_id=request.state.trace_id
        )
        from pda_api.voice_providers import invalidate_speech_providers

        invalidate_speech_providers(app)
        return result

    @app.exception_handler(CharacterConflict)
    async def conflict(request: Request, exc: CharacterConflict):
        code = str(exc) or "idempotency_conflict"
        return JSONResponse(
            status_code=409,
            content={
                "code": code,
                "message": "구성 연결·버전 또는 처리 중인 대화를 확인해 주세요.",
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterBundleInvalid)
    async def bundle_invalid(request: Request, exc: CharacterBundleInvalid):
        return JSONResponse(
            status_code=400,
            content={
                "code": exc.code,
                "message": exc.message or "캐릭터 묶음을 활성화할 수 없습니다.",
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterValidationUnavailable)
    async def validation_unavailable(
        request: Request, exc: CharacterValidationUnavailable
    ):
        return JSONResponse(
            status_code=503,
            content={
                "code": exc.code,
                "message": exc.message,
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterCardServiceError)
    async def card_fill_error(request: Request, exc: CharacterCardServiceError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.code,
                "message": exc.message,
                "trace_id": str(request.state.trace_id),
            },
        )
