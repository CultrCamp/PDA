"""Data-source egress is pinned even when DNS or environment proxies change."""

import asyncio

import httpx2
import pytest

from pda_mcp.sources.config import Target
from pda_mcp.sources.network import request


def test_source_uses_pinned_ip_and_original_tls_identity() -> None:
    def endpoint(req: httpx2.Request) -> httpx2.Response:
        assert str(req.url) == "https://192.0.2.8:9443/status"
        assert req.headers["host"] == "example.test:9443"
        assert req.extensions["sni_hostname"] == "example.test"
        assert req.headers["authorization"] == "Bearer source-only"
        return httpx2.Response(200, json={"status": "ok"})

    target = Target(
        endpoint="https://example.test:9443/status",
        address="192.0.2.8",
        token="source-only",
    )
    response = asyncio.run(request(target, transport=httpx2.MockTransport(endpoint)))
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "169.254.169.254", "::1", "fe80::1", "0.0.0.0", "localhost"],
)
def test_source_rejects_unusable_or_metadata_targets(address: str) -> None:
    with pytest.raises(ValueError):
        Target(endpoint="https://example.test", address=address)


@pytest.mark.parametrize("code,body", [(302, b""), (200, b"a" * 262145)])
def test_redirects_and_unbounded_responses_are_rejected(code: int, body: bytes) -> None:
    def upstream(req: httpx2.Request) -> httpx2.Response:
        assert req.url.host == "192.0.2.8"
        return httpx2.Response(
            code, headers={"Location": "https://other.test"}, content=body
        )

    target = Target(endpoint="https://example.test", address="192.0.2.8")
    with pytest.raises(ValueError, match="redirect_denied|response_too_large"):
        asyncio.run(request(target, transport=httpx2.MockTransport(upstream)))
