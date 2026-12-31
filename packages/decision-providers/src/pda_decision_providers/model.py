"""Canonical decision request/response model (ADR-022, requirements §4.1)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pda_decision_providers.errors import DecisionInvalidInput


class DecisionOutcome(StrEnum):
    """Canonical outcomes a decision model can return."""

    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    QUARANTINE = "QUARANTINE"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    APPROVE = "APPROVE"
    DENY = "DENY"


@dataclass(frozen=True, slots=True)
class DecisionTarget:
    provider_id: str
    model_id: str
    model_version: str | None = None
    policy_name: str | None = None
    experiment_bucket: str | None = None

    def __post_init__(self) -> None:
        if not self.provider_id.strip():
            raise DecisionInvalidInput("target.provider_id is required")
        if not self.model_id.strip():
            raise DecisionInvalidInput("target.model_id is required")


@dataclass(frozen=True, slots=True)
class DecisionSubject:
    entity_type: str
    entity_id: str

    def __post_init__(self) -> None:
        if not self.entity_type.strip():
            raise DecisionInvalidInput("subject.entity_type is required")
        if not self.entity_id.strip():
            raise DecisionInvalidInput("subject.entity_id is required")


@dataclass(frozen=True, slots=True)
class DecisionOptions:
    explain: bool = False
    shadow_mode: bool = False
    timeout_ms: int | None = None

    def __post_init__(self) -> None:
        if self.timeout_ms is not None and self.timeout_ms <= 0:
            raise DecisionInvalidInput("options.timeout_ms must be positive")


@dataclass(frozen=True, slots=True)
class CanonicalDecisionRequest:
    target: DecisionTarget
    subject: DecisionSubject
    features: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    trace_id: str | None = None
    idempotency_key: str | None = None
    caller_service: str | None = None
    timestamp: datetime | None = None
    options: DecisionOptions = field(default_factory=DecisionOptions)

    def __post_init__(self) -> None:
        if self.timestamp is not None:
            if self.timestamp.tzinfo is None:
                raise DecisionInvalidInput("timestamp must be timezone-aware UTC")
            object.__setattr__(self, "timestamp", self.timestamp.astimezone(UTC))


@dataclass(frozen=True, slots=True)
class DecisionReason:
    code: str
    description: str = ""


@dataclass(frozen=True, slots=True)
class CanonicalDecisionResponse:
    decision_id: str
    provider_id: str
    model_version: str | None
    outcome: DecisionOutcome
    score: float
    reasons: tuple[DecisionReason, ...] = ()
    latency_ms: int = 0
    raw_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.decision_id.strip():
            raise DecisionInvalidInput("decision_id is required")
        if not math.isfinite(self.score):
            raise DecisionInvalidInput("score must be finite")


@dataclass(frozen=True, slots=True)
class CanonicalDecisionAudit:
    decision_id: str
    provider_id: str
    outcome: DecisionOutcome
    raw_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderHealthStatus:
    provider_id: str
    healthy: bool
    detail: str | None = None
