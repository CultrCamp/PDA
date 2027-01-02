"""Server-only speech source selection; configured models are trusted, audio requests decide support."""

from dataclasses import dataclass
from time import monotonic
from typing import Literal, TypedDict
from uuid import UUID

from fastapi import FastAPI

from pda_persistence.characters import CharacterBundle, CharacterConflict
from pda_persistence.providers import (
    ProviderNotFound,
    ProviderUnavailable,
    ProviderView,
)
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.llm import LLMEndpointBlocked
from pda_providers.request_queues import request_queue_for_source
from pda_providers.speech import (
    SpeechProviderError,
    STTProvider,
    TTSProvider,
)


class SpeechPreferences(TypedDict):
    voice: str | None
    language: str | None
    style: str | None


@dataclass(frozen=True, slots=True)
class SpeechProviderTarget:
    provider: STTProvider | TTSProvider
    adapter_type: str
    model: str
    voice: str | None
    character: CharacterBundle | None
    provider_id: UUID | None = None
    provider_key: str | None = None
    pricing_version: int | None = None
    soft_limit_warning: bool = False
    currency: str = "USD"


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


type _SpeechCacheKey = tuple[UUID, str, UUID | None]
type _SpeechCacheEntry = tuple[float, object, tuple[object, ...], SpeechProviderTarget]


def _cache(app: FastAPI) -> dict[_SpeechCacheKey, _SpeechCacheEntry]:
    cache = getattr(app.state, _CACHE_ATTR, None)
    if cache is None:
        cache = {}
        setattr(app.state, _CACHE_ATTR, cache)
    return cache


async def _speech_usage(
    app: FastAPI, owner_id: UUID, item: ProviderView
) -> float:
    store = getattr(app.state, "providers_store", None)
    if store is None:
        raise ProviderUnavailable("Provider store unavailable")
    policy = item.usage_policy
    return await store.windowed_usage(
        owner_id,
        item.id,
        metric=policy.metric,
        window=policy.window,
    )


async def _speech_policy_available(
    app: FastAPI, owner_id: UUID, item: ProviderView
) -> bool:
    """Return False only when a hard limit is already reached.

    Soft limits stay available and carry a warning flag on the usage record.
    An unreadable usage store fails closed for an enforced hard limit.
    """

    policy = item.usage_policy
    if policy.mode != "hard" or policy.threshold is None:
        return True
    try:
        used = await _speech_usage(app, owner_id, item)
    except (ProviderUnavailable, AttributeError, OSError, ValueError):
        return False
    return used < float(policy.threshold)


async def _target_from_item(
    app: FastAPI,
    owner_id: UUID,
    item: ProviderView,
    capability: Literal["stt", "tts"],
    *,
    model: str,
    voice: str | None,
    character: CharacterBundle | None,
) -> SpeechProviderTarget:
    policy = item.usage_policy
    soft_limit_warning = False
    if policy.mode != "unlimited" and policy.threshold is not None:
        try:
            used = await _speech_usage(app, owner_id, item)
        except (ProviderUnavailable, AttributeError, OSError, ValueError):
            raise SpeechProviderError("quota_unavailable") from None
        if used >= float(policy.threshold):
            if policy.mode == "hard":
                raise SpeechProviderError("quota_unavailable")
            soft_limit_warning = True
    secret = await app.state.providers_store.read_secret(owner_id, item.id)
    config = ProviderConnectionConfig(
        base_url=item.endpoint,
        timeout_seconds=item.timeout_seconds,
        connect_timeout_seconds=min(item.timeout_seconds, 10.0),
    )
    transport = getattr(app.state, "providers_transport", None)
    adapter = get_adapter(item.adapter_type)
    if capability not in adapter.supported_capabilities:
        raise SpeechProviderError("not_configured")
    capabilities = adapter.speech_capabilities(
        capability,
        cached_voices=tuple(item.capability.voices),
        voice=voice,
    )
    factory = adapter.create_stt if capability == "stt" else adapter.create_tts
    try:
        provider = factory(
            AdapterContext(
                config,
                lambda: secret,
                transport,
                request_queue=request_queue_for_source(
                    item.id, item.queue.to_config(), revision=item.policy_version
                ),
            ),
            model,
            capabilities,
        )
    except LLMEndpointBlocked:
        raise SpeechProviderError("endpoint_blocked") from None
    return SpeechProviderTarget(
        provider=provider,
        adapter_type=item.adapter_type,
        model=model,
        voice=voice,
        character=character,
        provider_id=item.id,
        provider_key=item.provider_key,
        pricing_version=policy.version,
        soft_limit_warning=soft_limit_warning,
        currency=policy.currency,
    )


async def resolve_speech_target(
    app: FastAPI,
    owner_id: UUID,
    capability: Literal["stt", "tts"],
    *,
    character: CharacterBundle | None = None,
) -> SpeechProviderTarget:
    resolved_character = (
        character if character is not None else await _active_character(app, owner_id)
    )
    voice = _effective_voice(resolved_character) if capability == "tts" else None
    injected = getattr(app.state, f"voice_{capability}", None)
    if injected is not None:
        return SpeechProviderTarget(
            provider=injected,
            adapter_type="injected",
            model="",
            voice=voice,
            character=resolved_character,
            provider_id=None,
            provider_key="injected",
        )
    store = getattr(app.state, "providers_store", None)
    if store is None:
        raise SpeechProviderError("not_configured")
    item = await _selected(app, owner_id, capability, character=resolved_character)
    if item is None:
        raise SpeechProviderError("not_configured")
    model = item.capability_models[capability]
    selection = (
        item.id,
        item.updated_at,
        item.adapter_type,
        model,
        voice,
        resolved_character.id if resolved_character is not None else None,
        resolved_character.version if resolved_character is not None else None,
    )
    cache = _cache(app)
    resolved_character_id = (
        resolved_character.id if resolved_character is not None else None
    )
    key = (owner_id, capability, resolved_character_id)
    cached = cache.get(key)
    if (
        cached is not None
        and cached[0] > monotonic()
        and cached[1] is store
        and cached[2] == selection
    ):
        return cached[3]
    generation = getattr(app.state, _CACHE_GENERATION_ATTR, 0)
    target = await _target_from_item(
        app,
        owner_id,
        item,
        capability,
        model=model,
        voice=voice,
        character=resolved_character,
    )
    if getattr(app.state, _CACHE_GENERATION_ATTR, 0) == generation:
        cache[key] = (
            monotonic() + SPEECH_PROVIDER_CACHE_TTL_SECONDS,
            store,
            selection,
            target,
        )
    return target


async def resolve_speech_binding_target(
    app: FastAPI,
    owner_id: UUID,
    *,
    provider_id: UUID,
    model: str,
    voice: str | None,
    character: CharacterBundle | None = None,
) -> SpeechProviderTarget:
    store = getattr(app.state, "providers_store", None)
    if store is None:
        raise SpeechProviderError("not_configured")
    try:
        item = await store.get_provider(owner_id, provider_id)
    except ProviderNotFound:
        raise SpeechProviderError("not_configured") from None
    if not item.enabled or "tts" not in item.capabilities:
        raise SpeechProviderError("not_configured")
    if item.capability_models.get("tts") != model:
        raise SpeechProviderError("unsupported_model")
    return await _target_from_item(
        app,
        owner_id,
        item,
        "tts",
        model=model,
        voice=voice,
        character=character,
    )


async def resolve_speech_provider(
    app: FastAPI,
    owner_id: UUID,
    capability: Literal["stt", "tts"],
    *,
    character: CharacterBundle | None = None,
) -> STTProvider | TTSProvider:
    target = await resolve_speech_target(app, owner_id, capability, character=character)
    return target.provider


async def speech_capabilities(app: FastAPI, owner_id: UUID) -> dict:
    result: dict[str, dict[str, object]] = {}
    character = await _active_character(app, owner_id)
    default_adapter = get_adapter("openai_compatible")
    for capability in ("stt", "tts"):
        injected = getattr(app.state, f"voice_{capability}", None)
        item = (
            None
            if injected is not None
            else await _selected(app, owner_id, capability, character=character)
        )
        available = injected is not None or (
            item is not None
            and await _speech_policy_available(app, owner_id, item)
        )
        voice = _effective_voice(character) if capability == "tts" else None
        if injected is not None:
            options = await injected.capabilities()
        elif item is not None:
            adapter = get_adapter(item.adapter_type)
            if capability in adapter.supported_capabilities:
                options = adapter.speech_capabilities(
                    capability,
                    cached_voices=tuple(item.capability.voices),
                    voice=voice,
                )
            else:
                available = False
                options = default_adapter.speech_capabilities(capability, voice=voice)
        else:
            options = default_adapter.speech_capabilities(capability, voice=voice)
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
