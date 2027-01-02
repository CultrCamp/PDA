"""Availability endpoint tests (Issue #36)."""

from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_mcp.model import IntegrationKind

ORIGIN = "http://testserver"
PATH = "/api/v1/ops/availability"
FORBIDDEN_TEXT = ("인터넷", "ISP", "호스트", "원인", "장애")


def _authorize(owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    return authorize


class _Provider:
    def __init__(
        self,
        endpoint: str,
        *,
        enabled: bool = True,
        capabilities: tuple[str, ...] = ("llm",),
    ) -> None:
        self.endpoint = endpoint
        self.enabled = enabled
        self.capabilities = capabilities


class _ProviderStore:
    def __init__(self, providers: list[_Provider]) -> None:
        self._providers = providers

    async def list_providers(self, owner_id: UUID) -> list[_Provider]:
        del owner_id
        return list(self._providers)


class _Subscription:
    def __init__(self, endpoint: str, *, active: bool = True) -> None:
        self.endpoint = endpoint
        self.active = active


class _NotificationStore:
    def __init__(self, subscriptions: list[_Subscription]) -> None:
        self._subscriptions = subscriptions

    async def list_subscriptions(self, owner_id: UUID) -> list[_Subscription]:
        del owner_id
        return list(self._subscriptions)


class _Dispatcher:
    def __init__(self, configured: bool) -> None:
        self._configured = configured

    @property
    def configured(self) -> bool:
        return self._configured


class _Integration:
    def __init__(
        self,
        endpoint: str,
        *,
        kind: IntegrationKind = IntegrationKind.MCP_HTTP,
        enabled: bool = True,
    ) -> None:
        self.endpoint = endpoint
        self.kind = kind
        self.enabled = enabled


class _Manager:
    def __init__(self, integrations: list[_Integration]) -> None:
        self._integrations = integrations

    async def list_integrations(self, owner_id: UUID) -> list[_Integration]:
        del owner_id
        return list(self._integrations)


def _assert_safe_response(text: str, body: dict[str, object]) -> None:
    assert set(body) == {"external", "local", "auth"}
    for forbidden in FORBIDDEN_TEXT:
        assert forbidden not in text
    assert "example.test" not in text


def test_availability_requires_auth_and_disables_cache() -> None:
    with TestClient(create_app()) as client:
        response = client.get(PATH)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_availability_reports_unconfigured_defaults() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert body == {
        "external": {
            "ai": "unconfigured",
            "push": "unconfigured",
            "idp": "unconfigured",
            "mcp": "unconfigured",
            "remote_access": "unknown",
        },
        "local": {
            "checks": "available",
            "alert": "available",
            "journal": "unavailable",
        },
        "auth": "valid",
    }
    _assert_safe_response(response.text, body)


def test_availability_probes_configured_endpoints_and_caches_results() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.providers_store = _ProviderStore(
        [_Provider("https://ai.example.test/v1")]
    )
    app.state.notification_store = _NotificationStore(
        [_Subscription("https://push.example.test/endpoint")]
    )
    app.state.push_dispatcher = _Dispatcher(True)
    app.state.mcp_manager = _Manager([_Integration("https://mcp.example.test/mcp")])
    calls: list[str] = []

    async def probe(url: str) -> bool:
        calls.append(url)
        return "ai.example.test" in url

    app.state.availability_probe = probe
    with TestClient(app, base_url=ORIGIN) as client:
        first = client.get(PATH)
        second = client.get(PATH)
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "no-store"
    body = first.json()
    assert body["external"] == {
        "ai": "available",
        "push": "unavailable",
        "idp": "unconfigured",
        "mcp": "unavailable",
        "remote_access": "unknown",
    }
    assert second.json() == body
    assert calls == [
        "https://ai.example.test/v1",
        "https://push.example.test/endpoint",
        "https://mcp.example.test/mcp",
    ]
    _assert_safe_response(first.text, body)


def test_availability_unavailable_and_probe_replacement_bypasses_cache() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.providers_store = _ProviderStore(
        [
            _Provider("https://ai.example.test/v1"),
            _Provider(
                "https://disabled.example.test/v1",
                enabled=False,
            ),
        ]
    )
    app.state.notification_store = _NotificationStore(
        [_Subscription("https://push.example.test/endpoint", active=False)]
    )
    app.state.push_dispatcher = _Dispatcher(True)
    app.state.mcp_manager = _Manager(
        [
            _Integration("https://mcp.example.test/mcp"),
            _Integration(
                "https://stdio.example.test/mcp",
                kind=IntegrationKind.MCP_STDIO,
            ),
        ]
    )
    failing_calls: list[str] = []

    async def failing_probe(url: str) -> bool:
        failing_calls.append(url)
        return False

    app.state.availability_probe = failing_probe
    with TestClient(app, base_url=ORIGIN) as client:
        first = client.get(PATH)
        body = first.json()
        assert body["external"] == {
            "ai": "unavailable",
            "push": "unconfigured",
            "idp": "unconfigured",
            "mcp": "unavailable",
            "remote_access": "unknown",
        }
        assert failing_calls == [
            "https://ai.example.test/v1",
            "https://mcp.example.test/mcp",
        ]

        succeeding_calls: list[str] = []

        async def succeeding_probe(url: str) -> bool:
            succeeding_calls.append(url)
            return True

        app.state.availability_probe = succeeding_probe
        second = client.get(PATH)
        assert second.json()["external"]["ai"] == "available"
        assert second.json()["external"]["mcp"] == "available"
        assert succeeding_calls == [
            "https://ai.example.test/v1",
            "https://mcp.example.test/mcp",
        ]
    _assert_safe_response(first.text, body)
    _assert_safe_response(second.text, second.json())
