"""One-time setup token delivery (ADR-026): stdout only, never a file."""

from __future__ import annotations

import hashlib
import hmac
import sys

SETUP_TOKEN_TTL_SECONDS = 1800


def announce_setup_token(token: str) -> None:
    """Print the one-time setup token to stdout for the operator."""
    print(f"setup_token={token}", file=sys.stdout, flush=True)


def hash_setup_token(token: str) -> str:
    """Return the SHA-256 hex digest stored for a setup token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_setup_token(provided: str, token_hash: str) -> bool:
    """Compare a presented setup token against its stored hash in constant time."""
    return hmac.compare_digest(hash_setup_token(provided), token_hash)
