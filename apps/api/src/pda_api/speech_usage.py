"""Speech provider usage ledger recording (FR-23, #41).

TTS/STT calls are recorded with the ``audio_seconds`` billing unit, the
measured/estimated flag derived from actual audio bytes, the pricing version
in effect for the provider policy, and the soft-limit warning flag.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI

from pda_api.voice_providers import SpeechProviderTarget
from pda_logging.metrics import counter as _metric_counter
from pda_logging.metrics import summary as _metric_summary

logger = logging.getLogger(__name__)

# Low-cardinality speech families (#41): capability and bounded outcome only.
_SPEECH_REQUESTS_TOTAL = _metric_counter(
    "pda_speech_requests_total",
    "Speech provider calls by capability and outcome.",
)
_SPEECH_AUDIO_SECONDS_TOTAL = _metric_counter(
    "pda_speech_audio_seconds_total",
    "Speech audio seconds by capability and measured flag.",
)
_SPEECH_DURATION_SECONDS = _metric_summary(
    "pda_speech_duration_seconds",
    "Speech provider call duration in seconds by capability.",
)
_SPEECH_TTFT_SECONDS = _metric_summary(
    "pda_speech_ttft_seconds",
    "Speech time to first audio in seconds by capability.",
)


def observe_speech_metrics(
    *,
    capability: str,
    outcome: str,
    audio_seconds: float | None,
    measured: bool,
    latency_ms: int,
    ttft_ms: int | None,
) -> None:
    try:
        _SPEECH_REQUESTS_TOTAL.inc(
            {"capability": capability, "outcome": outcome}
        )
        if audio_seconds is not None and audio_seconds > 0:
            _SPEECH_AUDIO_SECONDS_TOTAL.inc(
                {
                    "capability": capability,
                    "measured": "true" if measured else "false",
                },
                audio_seconds,
            )
        _SPEECH_DURATION_SECONDS.observe(
            {"capability": capability}, max(0, latency_ms) / 1000.0
        )
        if ttft_ms is not None:
            _SPEECH_TTFT_SECONDS.observe(
                {"capability": capability}, max(0, ttft_ms) / 1000.0
            )
    except Exception:  # noqa: BLE001 - metrics must never break speech
        return


@dataclass(frozen=True, slots=True)
class SpeechUsageRecord:
    provider_id: UUID
    provider_key: str
    request_id: UUID
    model: str
    outcome: str
    error_code: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    measured: bool
    latency_ms: int
    ttft_ms: int | None
    estimated_cost: float | None
    currency: str
    soft_limit_warning: bool
    occurred_at: datetime
    pricing_version: int | None = None
    unit: Literal["tokens", "audio_seconds"] = "audio_seconds"
    audio_seconds: float | None = None


async def record_speech_usage(
    app: FastAPI,
    owner_id: UUID,
    *,
    capability: Literal["stt", "tts"],
    target: SpeechProviderTarget,
    request_id: UUID | None = None,
    outcome: str,
    error_code: str | None,
    audio_seconds: float | None,
    measured: bool,
    latency_ms: int,
    ttft_ms: int | None = None,
    model: str | None = None,
) -> bool:
    """Record one speech provider call in the usage ledger.

    Usage recording must never break speech, so store failures are logged and
    reported as ``False``.
    """

    observe_speech_metrics(
        capability=capability,
        outcome=outcome,
        audio_seconds=audio_seconds,
        measured=measured,
        latency_ms=latency_ms,
        ttft_ms=ttft_ms,
    )
    if target.provider_id is None:
        return False
    store = getattr(app.state, "providers_store", None)
    record_usage = getattr(store, "record_usage", None)
    if not callable(record_usage):
        return False
    record = SpeechUsageRecord(
        provider_id=target.provider_id,
        provider_key=target.provider_key or "unknown",
        request_id=request_id or uuid4(),
        model=model or target.model or "unknown",
        outcome=outcome,
        error_code=error_code,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        measured=measured,
        latency_ms=max(0, int(latency_ms)),
        ttft_ms=ttft_ms,
        estimated_cost=None,
        currency=target.currency,
        soft_limit_warning=target.soft_limit_warning,
        occurred_at=datetime.now(UTC),
        pricing_version=target.pricing_version,
        unit="audio_seconds",
        audio_seconds=audio_seconds,
    )
    try:
        await record_usage(owner_id, record)
    except Exception as exc:  # noqa: BLE001 - usage recording must not fail speech.
        logger.warning(
            "speech_usage_unrecorded provider_key=%s error=%s",
            target.provider_key or "unknown",
            type(exc).__name__,
        )
        return False
    return True
