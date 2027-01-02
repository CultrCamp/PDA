from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints

from pda_api.character_activation import (
    CHARACTER_DOMAIN,
    CharacterAuditBridge,
    CharacterValidationUnavailable,
    safe_character_audit_reason,
)
from pda_api.character_card import CharacterCardService, CharacterCardServiceError
from pda_api.server_locale import current_locale
from pda_persistence.characters import (
    ActiveCharacterMeta,
    CharacterActivate,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    StrictModel,
    VoiceUpdate,
)
from pda_persistence.chat import ChatUnavailable
from pda_persistence.i18n import translate_server_message
from pda_security.audit_bridge import emit_audit_write_failed, normalize_trace_id

_AUDIT_METHODS: dict[str, str] = {
    "switch": "record_switch",
    "core_edit": "record_core_edit",
    "binding_update": "record_binding_update",
    "package_import": "record_package_import",
    "package_export": "record_package_export",
}


def _character_audit_bridge(request: Request) -> Any:
    bridge = getattr(request.app.state, "character_audit_bridge", None)
    if bridge is None:
        bridge = CharacterAuditBridge()
        try:
            request.app.state.character_audit_bridge = bridge
        except Exception:  # noqa: BLE001 - audit wiring must not break requests.
            return bridge
    return bridge


def _record_character_audit(
    request: Request,
    owner: UUID,
    character_id: UUID,
    *,
    action: str,
    outcome: str,
    previous_version: int | str | None,
    new_version: int | str | None,
    generation: int,
    bundle_version: int | str | None = None,
    changed_fields: Sequence[str] | None = None,
    reason: str | None = None,
    denied: bool = False,
) -> None:
    try:
        bridge = _character_audit_bridge(request)
        method = getattr(bridge, _AUDIT_METHODS[action])
        method(
            actor_scope=f"owner:{owner}",
            character_id=character_id,
            previous_version=previous_version,
            new_version=new_version,
            generation=generation,
            bundle_version=bundle_version,
            outcome=outcome,
            reason=reason,
            changed_fields=changed_fields,
            trace_id=normalize_trace_id(getattr(request.state, "trace_id", None)),
            request_id=normalize_trace_id(getattr(request.state, "request_id", None)),
            denied=denied,
        )
    except Exception:  # noqa: BLE001 - audit failure must not change the outcome.
        emit_audit_write_failed(
            domain=CHARACTER_DOMAIN,
            action=action,
            denied=denied,
        )
        return


class ActiveCharacterView(CharacterBundle):
    active: ActiveCharacterMeta


class CharacterCardFillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_card: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=16000),
    ]


class CharacterCardFillResponse(StrictModel):
    tone: str
    voice_style_description: str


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
            locale=current_locale(request.app),
        )
        return CharacterCardFillResponse(
            tone=result.tone,
            voice_style_description=result.voice_style_description,
        )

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
            request_id=getattr(request.state, "request_id", None),
            locale=current_locale(request.app),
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
        try:
            result = await store(request).update_model(
                owner, character_id, body, trace_id=request.state.trace_id
            )
        except Exception as exc:
            denied = isinstance(exc, CharacterConflict)
            _record_character_audit(
                request,
                owner,
                character_id,
                action="binding_update",
                outcome="denied" if denied else "failed",
                previous_version=body.expected_version,
                new_version=None,
                generation=body.expected_version,
                bundle_version=body.expected_version,
                changed_fields=("model_id", "rig_path"),
                reason=safe_character_audit_reason(exc),
                denied=denied,
            )
            raise
        _record_character_audit(
            request,
            owner,
            character_id,
            action="binding_update",
            outcome="ok",
            previous_version=body.expected_version,
            new_version=result.version,
            generation=result.version,
            bundle_version=result.version,
            changed_fields=("model_id", "rig_path"),
        )
        return result

    @app.patch("/api/v1/characters/{character_id}/personality")
    async def personality(
        request: Request,
        character_id: UUID,
        body: PersonalityUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterBundle:
        try:
            result = await store(request).update_personality(
                owner, character_id, body, trace_id=request.state.trace_id
            )
        except Exception as exc:
            denied = isinstance(exc, CharacterConflict)
            _record_character_audit(
                request,
                owner,
                character_id,
                action="core_edit",
                outcome="denied" if denied else "failed",
                previous_version=body.expected_version,
                new_version=None,
                generation=body.expected_version,
                changed_fields=("tone", "system_prompt", "voice_style_description"),
                reason=safe_character_audit_reason(exc),
                denied=denied,
            )
            raise
        _record_character_audit(
            request,
            owner,
            character_id,
            action="core_edit",
            outcome="ok",
            previous_version=body.expected_version,
            new_version=result.version,
            generation=result.version,
            changed_fields=("tone", "system_prompt", "voice_style_description"),
        )
        return result

    @app.patch("/api/v1/characters/{character_id}/voice")
    async def voice(
        request: Request,
        character_id: UUID,
        body: VoiceUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterBundle:
        try:
            result = await store(request).update_voice(
                owner, character_id, body, trace_id=request.state.trace_id
            )
        except Exception as exc:
            denied = isinstance(exc, CharacterConflict)
            _record_character_audit(
                request,
                owner,
                character_id,
                action="binding_update",
                outcome="denied" if denied else "failed",
                previous_version=body.expected_version,
                new_version=None,
                generation=body.expected_version,
                bundle_version=body.expected_version,
                changed_fields=(
                    "provider_id",
                    "voice",
                    "style",
                    "voice_style_description",
                ),
                reason=safe_character_audit_reason(exc),
                denied=denied,
            )
            raise
        _record_character_audit(
            request,
            owner,
            character_id,
            action="binding_update",
            outcome="ok",
            previous_version=body.expected_version,
            new_version=result.version,
            generation=result.version,
            bundle_version=result.version,
            changed_fields=(
                "provider_id",
                "voice",
                "style",
                "voice_style_description",
            ),
        )
        from pda_api.voice_providers import invalidate_speech_providers

        invalidate_speech_providers(app)
        return result

    @app.exception_handler(CharacterConflict)
    async def conflict(request: Request, exc: CharacterConflict):
        locale = current_locale(request.app)
        code = str(exc) or "idempotency_conflict"
        return JSONResponse(
            status_code=409,
            content={
                "code": code,
                "message": translate_server_message("character.conflict", locale),
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterBundleInvalid)
    async def bundle_invalid(request: Request, exc: CharacterBundleInvalid):
        locale = current_locale(request.app)
        return JSONResponse(
            status_code=400,
            content={
                "code": exc.code,
                "message": exc.message
                or translate_server_message("character.bundle_invalid", locale),
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterValidationUnavailable)
    async def validation_unavailable(
        request: Request, exc: CharacterValidationUnavailable
    ):
        locale = current_locale(request.app)
        message = exc.message
        if exc.message_key is not None:
            default_message = translate_server_message(exc.message_key, "ko")
            if message == default_message:
                message = translate_server_message(exc.message_key, locale)
        return JSONResponse(
            status_code=503,
            content={
                "code": exc.code,
                "message": message,
                "trace_id": str(request.state.trace_id),
            },
        )

    @app.exception_handler(CharacterCardServiceError)
    async def card_fill_error(request: Request, exc: CharacterCardServiceError):
        locale = current_locale(request.app)
        message = exc.message
        if exc.message_key is not None:
            message = translate_server_message(exc.message_key, locale)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.code,
                "message": message,
                "trace_id": str(request.state.trace_id),
            },
        )
