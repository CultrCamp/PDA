"""Server-only speech source selection; configured models are trusted, audio requests decide support."""

from time import monotonic
from typing import Literal, TypedDict
from uuid import UUID

from fastapi import FastAPI

from pda_persistence.characters import CharacterBundle, CharacterConflict
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.llm import LLMEndpointBlocked
from pda_providers.request_queues import request_queue_for_source
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    STTProvider,
    TTSProvider,
)


def _options(capability: str, *, voice: str | None = None) -> SpeechCapabilities:
    if capability == "tts":
        return SpeechCapabilities(
            voices=(voice,) if voice else (),
            supports_style=True,
        )
    return SpeechCapabilities(supports_language=True)


def _typecast_tts_capabilities(item) -> SpeechCapabilities:
    return SpeechCapabilities(
        voices=tuple(item.capability.voices),
        supports_language=True,
        supports_style=True,
        supports_timing=False,
        sample_rate=32_000,
        audio_format="pcm_s16le",
    )


class SpeechPreferences(TypedDict):
    voice: str | None
    language: str | None
    style: str | None


def _capability_options(item, capability: Literal["stt"]):
    speech_options = getattr(item, "speech_options", None)
    return getattr(speech_options, capability, None)


async def _active_character(app: FastAPI, owner_id: UUID) -> CharacterBundle | None:
    characters = getattr(app.state, "characters", None)
    if characters is None:
        return None
    try:
        return await characters.active(owner_id)
    except CharacterConflict as exc:
        if str(exc) != "character_mapping_required":
            raise
        return None


def _effective_voice(character: CharacterBundle | None) -> str | None:
    return character.voice.voice if character is not None else None


def _effective_style(character: CharacterBundle | None) -> str | None:
    return character.voice.style if character is not None else None


async def speech_preferences(app: FastAPI, owner_id: UUID) -> SpeechPreferences:
    character = await _active_character(app, owner_id)
    stt = await _selected(app, owner_id, "stt", character=character)
    stt_options = _capability_options(stt, "stt")
    return {
        "voice": _effective_voice(character),
        "language": stt_options.language if stt_options is not None else "ko",
        "style": _effective_style(character),
    }


async def _selected(
    app: FastAPI,
    owner_id: UUID,
    capability: str,
    *,
    character: CharacterBundle | None = None,
):
    store = getattr(app.state, "providers_store", None)
    if store is None:
        return None
    items = [
        p
        for p in await store.list_providers(owner_id)
        if p.enabled
        and capability in p.capabilities
        and p.capability_models.get(capability)
    ]
    items.sort(key=lambda p: (not p.is_default, p.fallback_order, str(p.id)))
    if character is not None and capability == "tts":
        return next((p for p in items if p.id == character.voice.provider_id), None)
    return items[0] if items else None


SPEECH_PROVIDER_CACHE_TTL_SECONDS = 60.0

_CACHE_ATTR = "_speech_provider_cache"
_CACHE_GENERATION_ATTR = "_speech_provider_cache_generation"


def invalidate_speech_providers(app: FastAPI) -> None:
    cache = getattr(app.state, _CACHE_ATTR, None)
    if cache is not None:
        cache.clear()
    setattr(
        app.state,
        _CACHE_GENERATION_ATTR,
        getattr(app.state, _CACHE_GENERATION_ATTR, 0) + 1,
    )


def _cache(
    app: FastAPI,
) -> dict[tuple[UUID, str], tuple[float, object, object, STTProvider | TTSProvider]]:
    cache = getattr(app.state, _CACHE_ATTR, None)
    if cache is None:
        cache = {}
        setattr(app.state, _CACHE_ATTR, cache)
    return cache


async def resolve_speech_provider(
    app: FastAPI, owner_id: UUID, capability: Literal["stt", "tts"]
) -> STTProvider | TTSProvider:
    injected = getattr(app.state, f"voice_{capability}", None)
    if injected is not None:
        return injected
    store = getattr(app.state, "providers_store", None)
    if store is None:
        raise SpeechProviderError("not_configured")
    character = await _active_character(app, owner_id)
    item = await _selected(app, owner_id, capability, character=character)
    if item is None:
        raise SpeechProviderError("not_configured")
    voice = _effective_voice(character) if capability == "tts" else None
    selection = (
        item.id,
        item.updated_at,
        item.capability_models[capability],
        voice,
        character.id if character is not None else None,
        character.version if character is not None else None,
    )
    cache = _cache(app)
    key = (owner_id, capability)
    cached = cache.get(key)
    if (
        cached is not None
        and cached[0] > monotonic()
        and cached[1] is store
        and cached[2] == selection
    ):
        return cached[3]
    generation = getattr(app.state, _CACHE_GENERATION_ATTR, 0)
    # Without atomic reservations, even request-count limits cannot be enforced safely.
    if item.usage_policy.mode == "hard":
        raise SpeechProviderError("quota_unavailable")
    secret = await app.state.providers_store.read_secret(owner_id, item.id)
    config = ProviderConnectionConfig(
        base_url=item.endpoint,
        timeout_seconds=item.timeout_seconds,
        connect_timeout_seconds=min(item.timeout_seconds, 10.0),
    )
    transport = getattr(app.state, "providers_transport", None)
    model = item.capability_models[capability]
    adapter = get_adapter(item.adapter_type)
    factory = adapter.create_stt if capability == "stt" else adapter.create_tts
    capabilities = (
        _typecast_tts_capabilities(item)
        if item.adapter_type == "typecast"
        else _options(capability, voice=voice)
    )
    try:
        provider = factory(
            AdapterContext(
                config,
                lambda: secret,
                transport,
                request_queue=(
                    request_queue_for_source(
                        item.id, item.queue.to_config(), revision=item.policy_version
                    )
                    if item.adapter_type == "openai_compatible"
                    else None
                ),
            ),
            model,
            capabilities,
        )
    except LLMEndpointBlocked:
        raise SpeechProviderError("endpoint_blocked") from None
    if getattr(app.state, _CACHE_GENERATION_ATTR, 0) == generation:
        cache[key] = (
            monotonic() + SPEECH_PROVIDER_CACHE_TTL_SECONDS,
            store,
            selection,
            provider,
        )
    return provider


async def speech_capabilities(app: FastAPI, owner_id: UUID) -> dict:
    result = {}
    character = await _active_character(app, owner_id)
    for capability in ("stt", "tts"):
        injected = getattr(app.state, f"voice_{capability}", None)
        item = (
            None
            if injected is not None
            else await _selected(app, owner_id, capability, character=character)
        )
        available = injected is not None or (
            item is not None and item.usage_policy.mode != "hard"
        )
        if (
            injected is None
            and item is not None
            and item.adapter_type == "typecast"
            and capability != "tts"
        ):
            available = False
        if injected is not None:
            options = await injected.capabilities()
        elif item is not None and item.adapter_type == "typecast":
            options = _typecast_tts_capabilities(item)
        else:
            voice = _effective_voice(character) if capability == "tts" else None
            options = _options(capability, voice=voice)
        result[capability] = {"available": available}
        if capability == "stt":
            result[capability]["supports_language"] = options.supports_language
        else:
            result[capability].update(
                voices=list(options.voices) if available else [],
                supports_style=options.supports_style,
                supports_timing=options.supports_timing,
            )
    return result
