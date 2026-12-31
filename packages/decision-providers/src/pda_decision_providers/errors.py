"""Normalized decision error codes (ADR-022, requirements §4.3)."""

from __future__ import annotations

from enum import StrEnum

from pda_request_queue import RequestQueueFull


class DecisionErrorCode(StrEnum):
    INVALID_INPUT = "DECISION_INVALID_INPUT"
    UNAUTHORIZED = "DECISION_UNAUTHORIZED"
    MODEL_NOT_FOUND = "DECISION_MODEL_NOT_FOUND"
    TIMEOUT = "DECISION_TIMEOUT"
    RATE_LIMITED = "DECISION_RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "DECISION_PROVIDER_UNAVAILABLE"
    INTERNAL_ERROR = "DECISION_INTERNAL_ERROR"
    QUEUE_FULL = RequestQueueFull.code


class DecisionError(Exception):
    """Base error carrying a normalized decision error code."""

    code: DecisionErrorCode = DecisionErrorCode.INTERNAL_ERROR

    def __init__(
        self, message: str, *, retry_after_seconds: float | None = None
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class DecisionInvalidInput(DecisionError):
    code = DecisionErrorCode.INVALID_INPUT


class DecisionUnauthorized(DecisionError):
    code = DecisionErrorCode.UNAUTHORIZED


class DecisionModelNotFound(DecisionError):
    code = DecisionErrorCode.MODEL_NOT_FOUND


class DecisionTimeout(DecisionError):
    code = DecisionErrorCode.TIMEOUT


class DecisionRateLimited(DecisionError):
    code = DecisionErrorCode.RATE_LIMITED


class DecisionProviderUnavailable(DecisionError):
    code = DecisionErrorCode.PROVIDER_UNAVAILABLE


class DecisionInternalError(DecisionError):
    code = DecisionErrorCode.INTERNAL_ERROR


class DecisionQueueFull(DecisionError):
    code = DecisionErrorCode.QUEUE_FULL


class UnsupportedError(DecisionError):
    """The provider does not support the requested operation."""

    code = DecisionErrorCode.INVALID_INPUT


def error_for_code(code: DecisionErrorCode, message: str) -> DecisionError:
    """Create the concrete DecisionError subclass for a code."""
    match code:
        case DecisionErrorCode.INVALID_INPUT:
            return DecisionInvalidInput(message)
        case DecisionErrorCode.UNAUTHORIZED:
            return DecisionUnauthorized(message)
        case DecisionErrorCode.MODEL_NOT_FOUND:
            return DecisionModelNotFound(message)
        case DecisionErrorCode.TIMEOUT:
            return DecisionTimeout(message)
        case DecisionErrorCode.RATE_LIMITED:
            return DecisionRateLimited(message)
        case DecisionErrorCode.PROVIDER_UNAVAILABLE:
            return DecisionProviderUnavailable(message)
        case DecisionErrorCode.QUEUE_FULL:
            return DecisionQueueFull(message)
        case DecisionErrorCode.INTERNAL_ERROR:
            return DecisionInternalError(message)
