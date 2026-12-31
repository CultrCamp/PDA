"""Seam: MCP OAuth discovery and dynamic client registration."""

from __future__ import annotations

import asyncio

import httpx2
import pytest

from pda_mcp.discovery import (
    OAuthDiscoveryError,
    discover_oauth,
    is_client_id_metadata_url,
    register_oauth_client,
)
from pda_mcp.model import OAuth2Flow
from pda_security.safe_destination import SafeDestinationValidator

HTTP_HOST = "mcp.example.test"


def _validator(mapping: dict[str, set[str]] | None = None) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        if mapping and host in mapping:
            return set(mapping[host])
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def test_discovery_falls_back_to_well_known_and_auto_switches_flow() -> None:
    async def exercise() -> None:
        seen: list[tuple[str, str]] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            seen.append((request.method, url))
            if request.method == "POST" and url == f"https://{HTTP_HOST}/public/mcp":
                return httpx2.Response(200, json={"result": {}})
            if (
                url
                == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/public/mcp"
            ):
                return httpx2.Response(404)
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/public/mcp",
                        "authorization_servers": ["https://auth.example.test/tenant1"],
                        "scopes_supported": ["mcp.read", "mcp.write"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server/tenant1"
            ):
                return httpx2.Response(404)
            if (
                url
                == "https://auth.example.test/.well-known/openid-configuration/tenant1"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test/tenant1",
                        "authorization_endpoint": "https://auth.example.test/tenant1/authorize",
                        "token_endpoint": "https://auth.example.test/tenant1/token",
                        "registration_endpoint": "https://auth.example.test/tenant1/register",
                        "grant_types_supported": [
                            "authorization_code",
                            "refresh_token",
                        ],
                        "authorization_response_iss_parameter_supported": True,
                        "client_id_metadata_document_supported": True,
                    },
                )
            return httpx2.Response(404)

        discovery = await discover_oauth(
            f"https://{HTTP_HOST}/public/mcp",
            flow=OAuth2Flow.CLIENT_CREDENTIALS,
            transport=httpx2.MockTransport(handler),
            validator=_validator(),
        )
        assert discovery.issuer == "https://auth.example.test/tenant1"
        assert discovery.flow is OAuth2Flow.AUTHORIZATION_CODE
        assert discovery.token_url == "https://auth.example.test/tenant1/token"
        assert (
            discovery.authorization_url == "https://auth.example.test/tenant1/authorize"
        )
        assert discovery.scope == "mcp.read mcp.write"
        assert (
            discovery.registration_endpoint
            == "https://auth.example.test/tenant1/register"
        )
        assert discovery.authorization_response_iss_parameter_supported is True
        assert discovery.client_id_metadata_document_supported is True
        assert [url for _, url in seen] == [
            f"https://{HTTP_HOST}/public/mcp",
            f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/public/mcp",
            f"https://{HTTP_HOST}/.well-known/oauth-protected-resource",
            "https://auth.example.test/.well-known/oauth-authorization-server/tenant1",
            "https://auth.example.test/.well-known/openid-configuration/tenant1",
        ]

    asyncio.run(exercise())


def test_discovery_rejects_resource_and_issuer_mismatches() -> None:
    async def exercise() -> None:
        async def mismatch_resource(request: httpx2.Request) -> httpx2.Response:
            if request.method == "POST":
                return httpx2.Response(401)
            return httpx2.Response(
                200,
                json={
                    "resource": "https://other.example.test/mcp",
                    "authorization_servers": ["https://auth.example.test"],
                },
            )

        with pytest.raises(OAuthDiscoveryError, match="oauth_discovery_failed"):
            await discover_oauth(
                f"https://{HTTP_HOST}/mcp",
                flow=OAuth2Flow.CLIENT_CREDENTIALS,
                transport=httpx2.MockTransport(mismatch_resource),
                validator=_validator(),
            )

        async def mismatch_issuer(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            if request.method == "POST":
                return httpx2.Response(401)
            if "oauth-protected-resource" in url:
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                    },
                )
            return httpx2.Response(
                200,
                json={
                    "issuer": "https://honest.example.test",
                    "token_endpoint": "https://auth.example.test/token",
                },
            )

        with pytest.raises(OAuthDiscoveryError, match="oauth_discovery_failed"):
            await discover_oauth(
                f"https://{HTTP_HOST}/mcp",
                flow=OAuth2Flow.CLIENT_CREDENTIALS,
                transport=httpx2.MockTransport(mismatch_issuer),
                validator=_validator(),
            )

    asyncio.run(exercise())


def test_discovery_rejects_private_authorization_server_before_request() -> None:
    async def exercise() -> None:
        seen: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            seen.append(url)
            if request.method == "POST":
                return httpx2.Response(401)
            return httpx2.Response(
                200,
                json={
                    "resource": f"https://{HTTP_HOST}/mcp",
                    "authorization_servers": ["https://auth.example.test"],
                },
            )

        with pytest.raises(OAuthDiscoveryError, match="oauth_discovery_failed"):
            await discover_oauth(
                f"https://{HTTP_HOST}/mcp",
                flow=OAuth2Flow.CLIENT_CREDENTIALS,
                transport=httpx2.MockTransport(handler),
                validator=_validator({"auth.example.test": {"127.0.0.1"}}),
            )
        assert not any("auth.example.test" in url for url in seen)

    asyncio.run(exercise())


@pytest.mark.parametrize("field", ["token_endpoint", "authorization_endpoint"])
def test_discovery_rejects_unsafe_metadata_endpoint_before_request(field: str) -> None:
    async def exercise() -> None:
        seen: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            seen.append(url)
            if request.method == "POST":
                return httpx2.Response(401)
            if "oauth-protected-resource" in url:
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                    },
                )
            document: dict[str, object] = {
                "issuer": "https://auth.example.test",
                "token_endpoint": "https://auth.example.test/token",
                "authorization_endpoint": "https://auth.example.test/authorize",
            }
            document[field] = "https://internal.example.test/endpoint"
            return httpx2.Response(200, json=document)

        with pytest.raises(OAuthDiscoveryError, match="oauth_discovery_failed"):
            await discover_oauth(
                f"https://{HTTP_HOST}/mcp",
                flow=OAuth2Flow.AUTHORIZATION_CODE,
                transport=httpx2.MockTransport(handler),
                validator=_validator({"internal.example.test": {"127.0.0.1"}}),
            )
        assert not any("internal.example.test" in url for url in seen)

    asyncio.run(exercise())


def test_client_id_metadata_url_requires_https_and_path() -> None:
    assert is_client_id_metadata_url(
        "https://app.example.test/api/v1/integrations/oauth/client-metadata"
    )
    assert not is_client_id_metadata_url("https://app.example.test")
    assert not is_client_id_metadata_url("https://app.example.test/")
    assert not is_client_id_metadata_url(
        "http://app.example.test/api/v1/integrations/oauth/client-metadata"
    )


def test_client_registration_requires_https_and_bounds_response() -> None:
    async def exercise() -> None:
        with pytest.raises(OAuthDiscoveryError, match="oauth_registration_failed"):
            await register_oauth_client(
                "http://auth.example.test/register",
                flow=OAuth2Flow.CLIENT_CREDENTIALS,
                scope=None,
                validator=_validator(),
            )

        async def oversized(request: httpx2.Request) -> httpx2.Response:
            del request
            return httpx2.Response(201, json={"client_id": "x" * 64})

        with pytest.raises(OAuthDiscoveryError, match="oauth_registration_failed"):
            await register_oauth_client(
                "https://auth.example.test/register",
                flow=OAuth2Flow.CLIENT_CREDENTIALS,
                scope=None,
                transport=httpx2.MockTransport(oversized),
                validator=_validator(),
                max_response_bytes=32,
            )

    asyncio.run(exercise())
