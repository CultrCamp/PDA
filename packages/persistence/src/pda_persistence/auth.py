"""Authentication storage error boundary shared by the normalized auth stores."""

from __future__ import annotations


class AuthUnavailable(RuntimeError):
    pass
