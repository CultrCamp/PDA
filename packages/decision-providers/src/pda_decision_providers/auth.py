"""Authentication helpers for decision provider adapters (ADR-022, FR-09)."""

from __future__ import annotations

from collections.abc import Callable

from pda_decision_providers.config import AuthConfig
from pda_decision_providers.errors import DecisionUnauthorized

type TokenSupplier = Callable[[], str | None]


def auth_headers(auth: AuthConfig) -> dict[str, str]:
    """Build authentication headers for a provider call.

    A token supplier may return ``None`` when no credential is available; the
    request then proceeds unauthenticated and the provider decides.
    """
    supplier = auth.token_supplier
    if not callable(supplier):
        return {}
    token = supplier()
    if token is None or not str(token).strip():
        return {}
    if auth.auth_type == "bearer_token":
        return {"Authorization": f"Bearer {token}"}
    if auth.auth_type == "service_token":
        return {"X-Service-Token": str(token)}
    return {}


class RefreshingTokenSupplier:
    """Wraps a token supplier and refreshes once when a provider returns 401/403."""

    def __init__(self, supplier: TokenSupplier) -> None:
        self._supplier = supplier
        self._token: str | None = None

    def __call__(self) -> str | None:
        if self._token is None:
            self._token = self._supplier()
        return self._token

    def refresh(self) -> str | None:
        self._token = self._supplier()
        return self._token


def ensure_authorized(response_status: int) -> None:
    if response_status in (401, 403):
        raise DecisionUnauthorized("Decision provider rejected credentials")
