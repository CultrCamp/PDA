"""gRPC status code normalization (ADR-022, requirements §4.3)."""

from __future__ import annotations

from pda_decision_providers.errors import DecisionErrorCode

# Standard gRPC status names; numeric codes are also accepted.
GRPC_STATUS_MAP: dict[str, DecisionErrorCode] = {
    "INVALID_ARGUMENT": DecisionErrorCode.INVALID_INPUT,
    "UNAUTHENTICATED": DecisionErrorCode.UNAUTHORIZED,
    "PERMISSION_DENIED": DecisionErrorCode.UNAUTHORIZED,
    "NOT_FOUND": DecisionErrorCode.MODEL_NOT_FOUND,
    "DEADLINE_EXCEEDED": DecisionErrorCode.TIMEOUT,
    "RESOURCE_EXHAUSTED": DecisionErrorCode.RATE_LIMITED,
    "UNAVAILABLE": DecisionErrorCode.PROVIDER_UNAVAILABLE,
    "INTERNAL": DecisionErrorCode.INTERNAL_ERROR,
    "UNKNOWN": DecisionErrorCode.INTERNAL_ERROR,
}

_GRPC_NUMERIC: dict[int, DecisionErrorCode] = {
    3: DecisionErrorCode.INVALID_INPUT,
    16: DecisionErrorCode.UNAUTHORIZED,
    7: DecisionErrorCode.UNAUTHORIZED,
    5: DecisionErrorCode.MODEL_NOT_FOUND,
    4: DecisionErrorCode.TIMEOUT,
    8: DecisionErrorCode.RATE_LIMITED,
    14: DecisionErrorCode.PROVIDER_UNAVAILABLE,
    13: DecisionErrorCode.INTERNAL_ERROR,
    2: DecisionErrorCode.INTERNAL_ERROR,
}


def classify_grpc_status(status: str | int) -> DecisionErrorCode:
    """Map a gRPC status name or numeric code to a canonical error code."""
    if isinstance(status, int):
        return _GRPC_NUMERIC.get(status, DecisionErrorCode.INTERNAL_ERROR)
    return GRPC_STATUS_MAP.get(status.upper(), DecisionErrorCode.INTERNAL_ERROR)
