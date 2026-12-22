from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse

from pda_persistence.characters import (
    CharacterBundle,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceUpdate,
)
from pda_persistence.chat import ChatUnavailable


def install_characters(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def store(request: Request):
        repository = getattr(request.app.state, "characters", None)
        if repository is None:
            raise ChatUnavailable
        return repository

    @app.get("/api/v1/characters")
    async def listing(
        request: Request, owner: Annotated[UUID, Depends(authorize)]
    ) -> list[CharacterBundle]:
        return await store(request).list(owner)

    @app.get("/api/v1/characters/active")
    async def active(
        request: Request, owner: Annotated[UUID, Depends(authorize)]
    ) -> CharacterBundle:
        return await store(request).active(owner)

    @app.get("/api/v1/characters/{character_id}")
    async def detail(
        request: Request, character_id: UUID, owner: Annotated[UUID, Depends(authorize)]
    ) -> CharacterBundle:
        return await store(request).get(owner, character_id)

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
