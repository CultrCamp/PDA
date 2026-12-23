"""Authentication helpers for decision provider adapters (ADR-022, FR-09)."""

from __future__ import annotations

import ssl

from pda_decision_providers.config import AuthConfig, AuthType, TokenSupplier
from pda_decision_providers.errors import DecisionUnauthorized


def auth_headers(auth: AuthConfig) -> dict[str, str]:
    """Build authentication headers for a provider call.

    A token supplier may return ``None`` when no credential is available; the
    request then proceeds unauthenticated and the provider decides.
    """
    supplier = auth.token_supplier
    if supplier is None:
        return {}
    token = supplier()
    if token is None or not str(token).strip():
        return {}
    if auth.auth_type is AuthType.BEARER_TOKEN:
        return {"Authorization": f"Bearer {token}"}
    if auth.auth_type is AuthType.SERVICE_TOKEN:
        return {"X-Service-Token": str(token)}
    return {}


def build_tls_context(auth: AuthConfig) -> ssl.SSLContext | None:
    """Build an mTLS client SSL context when configured, else ``None``."""
    if auth.auth_type is not AuthType.MTLS:
        return None
    context = ssl.create_default_context(cafile=auth.ca_cert_path)
    if auth.client_cert_path:
        context.load_cert_chain(
            certfile=auth.client_cert_path,
            keyfile=auth.client_key_path,
        )
    return context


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
