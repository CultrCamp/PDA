"""One-time setup token delivery (ADR-026): stdout only, never a file."""

from __future__ import annotations

import sys


def announce_setup_token(token: str) -> None:
    """Print the one-time setup token to stdout for the operator."""
    print(f"setup_token={token}", file=sys.stdout, flush=True)
