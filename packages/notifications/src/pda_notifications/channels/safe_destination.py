"""Compatibility re-exports for SSRF-safe destination validation (#21, #313).

The implementation lives in :mod:`pda_security.safe_destination` so MCP HTTP,
OAuth and decision-provider clients share the same SSRF policy and pinned
transport. Existing notification imports keep working unchanged.
"""

from __future__ import annotations

from pda_security.safe_destination import (
    IPResolver,
    PinnedNetworkBackend,
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
    ValidatedDestination,
    open_pinned_socket,
    open_pinned_stream,
    redact_error_text,
    validate_host,
    validate_url,
)

__all__ = [
    "IPResolver",
    "PinnedNetworkBackend",
    "PinnedTransport",
    "SafeDestinationValidator",
    "UnsafeDestinationError",
    "ValidatedDestination",
    "open_pinned_socket",
    "open_pinned_stream",
    "redact_error_text",
    "validate_host",
    "validate_url",
]
