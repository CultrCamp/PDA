"""Decision model provider adapters (ADR-022)."""

from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
    UnsupportedError,
)
from pda_decision_providers.model import (
    CanonicalDecisionAudit,
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    DecisionOptions,
    DecisionOutcome,
    DecisionReason,
    DecisionSubject,
    DecisionTarget,
    ProviderHealthStatus,
)
from pda_decision_providers.provider import DecisionProviderAdapter

__all__ = [
    "CanonicalDecisionAudit",
    "CanonicalDecisionRequest",
    "CanonicalDecisionResponse",
    "DecisionError",
    "DecisionErrorCode",
    "DecisionOptions",
    "DecisionOutcome",
    "DecisionProviderAdapter",
    "DecisionReason",
    "DecisionSubject",
    "DecisionTarget",
    "ProviderHealthStatus",
    "UnsupportedError",
]
