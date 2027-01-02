"""Seam: /api/v1/integrations CRUD and widget capability API (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from pda_api.integrations import install_integrations
from pda_api.main import create_app
from pda_mcp.manager import MCPManager
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import TransportUnavailable, build_transport
from pda_mcp.widgets import WidgetEngine, WidgetRequest
from pda_security.safe_destination import SafeDestinationValidator

ORIGIN = "http://testserver"
HTTP_HOST = "mcp.example.test"


def _owner_authorizer(owner_id: UUID):
    async def authorize(request: Request):
        if request.method != "GET" and request.headers.get("origin") != ORIGIN:
            raise HTTPException(403)
        return owner_id

    return authorize


def _client_for_manager(manager: MCPManager, owner_id: UUID) -> TestClient:
    authorize = _owner_authorizer(owner_id)
    app = create_app(authorize=authorize, origin=ORIGIN)
    install_integrations(app, authorize, manager=manager)
    return TestClient(app, base_url=ORIGIN)


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _app_with_store(
    widget_definitions: list[dict[str, object]] | None = None,
    tool_definitions: list[dict[str, object]] | None = None,
    oauth_transport: httpx2.AsyncBaseTransport | None = None,
    prompt_definitions: list[dict[str, object]] | None = None,
    resource_definitions: list[dict[str, object]] | None = None,
    resource_template_definitions: list[dict[str, object]] | None = None,
) -> tuple[TestClient, UUID, InMemoryIntegrationStore, MCPManager]:
    owner_id = uuid4()

    async def default_oauth_handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(404)

    store = InMemoryIntegrationStore()
    manager = MCPManager(
        store,
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({"/srv/mcp"}),
        oauth_http_transport=(
            oauth_transport
            if oauth_transport is not None
            else httpx2.MockTransport(default_oauth_handler)
        ),
        validator=_public_validator(),
    )
    tools = (
        tool_definitions
        if tool_definitions is not None
        else [
            {"inputSchema": {"type": "object"}, "name": "status", "description": "read"}
        ]
    )

    async def discover(integration, config):
        return list(tools)

    definitions = (
        widget_definitions
        if widget_definitions is not None
        else [
            {
                "widget_id": "server-card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
            }
        ]
    )

    async def widgets(integration, config):
        return definitions

    async def prompts(integration, config):
        return list(prompt_definitions or [])

    async def resources(integration, config):
        return list(resource_definitions or [])

    async def resource_templates(integration, config):
        return list(resource_template_definitions or [])

    manager.discover = discover
    manager.discover_widgets = widgets
    manager.discover_prompts = prompts
    manager.discover_resources = resources
    manager.discover_resource_templates = resource_templates
    return _client_for_manager(manager, owner_id), owner_id, store, manager


def _app() -> tuple[TestClient, UUID]:
    client, owner_id, _store, _manager = _app_with_store()
    return client, owner_id


def _http_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "label": "monitoring",
        "kind": "mcp_http",
        "endpoint": f"https://{HTTP_HOST}/mcp",
    }
    body.update(overrides)
    return body


def _headers(client: TestClient) -> dict[str, str]:
    return {"Origin": ORIGIN}


def test_integrations_require_authentication() -> None:
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/integrations").status_code == 401
        assert anonymous.post("/api/v1/integrations", json={}).status_code == 401


def test_integration_crud_auto_discovers_widgets_without_capability_option() -> None:
    client, _owner = _app()
    with client:
        created = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert created.status_code == 201
        body = created.json()
        assert body["label"] == "monitoring"
        assert body["enabled"] is True
        assert "widget_enabled" not in body
        integration_id = body["id"]
        # Widgets are discovered automatically on registration; tools stay listed.
        tools = client.get(f"/api/v1/integrations/{integration_id}/tools")
        tool_items = tools.json()["items"]
        assert [t["name"] for t in tool_items] == ["status"]
        assert tool_items[0]["input_schema"] == {"type": "object"}
        assert tool_items[0]["output_schema"] is None
        widgets = client.get(f"/api/v1/integrations/{integration_id}/widgets").json()
        assert [w["widget_id"] for w in widgets["items"]] == ["server-card"]
        assert widgets["items"][0]["origin"] == "mcp"
        assert widgets["items"][0]["tool_name"] is None
        assert widgets["items"][0]["schema_fingerprint"] == ""
        assert (
            client.get(f"/api/v1/integrations/{integration_id}/tools").json()["items"][
                0
            ]["name"]
            == "status"
        )
        # The removed widget_enabled option is rejected instead of silently ignored.
        rejected_create = client.post(
            "/api/v1/integrations",
            json=_http_body(label="other", widget_enabled=True),
            headers=_headers(client),
        )
        assert rejected_create.status_code == 422
        rejected_patch = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json={"widget_enabled": True},
            headers=_headers(client),
        )
        assert rejected_patch.status_code == 422
        # Remove.
        removed = client.delete(
            f"/api/v1/integrations/{integration_id}", headers=_headers(client)
        )
        assert removed.status_code == 200
        assert client.get("/api/v1/integrations").json()["items"] == []


def test_widget_api_omits_placement_for_plain_and_legacy_widget_definitions() -> None:
    client, owner_id, store, _manager = _app_with_store(
        [
            {
                "widget_id": "plain-card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
            },
            {
                "widget_id": "legacy-card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
                "placement": "screen",
            },
            {
                "widget_id": "guideline-card",
                "mode": "guideline",
                "guideline": "show a table",
                "placement": "inline",
            },
        ]
    )
    with client:
        created = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert created.status_code == 201
        integration_id = created.json()["id"]
        items = client.get(f"/api/v1/integrations/{integration_id}/widgets").json()[
            "items"
        ]
        assert [item["widget_id"] for item in items] == [
            "plain-card",
            "legacy-card",
            "guideline-card",
        ]
        for item in items:
            assert "placement" not in item
            assert item["mode"] in {"template", "guideline"}
            assert item["version"] == 1
            assert item["enabled"] is True
            assert item["origin"] == "mcp"
            assert item["tool_name"] is None
            assert item["schema_fingerprint"] == ""

    async def render_plain_and_legacy() -> None:
        engine = WidgetEngine(store)
        for widget_id in ("plain-card", "legacy-card"):
            rendered = await engine.render(
                owner_id, WidgetRequest(widget_id=widget_id, data={"state": "ok"})
            )
            assert "<p>ok</p>" in rendered.html

    asyncio.run(render_plain_and_legacy())


def test_integration_accepts_public_https_endpoint_and_rejects_non_https() -> None:
    client, _owner = _app()
    with client:
        rejected = client.post(
            "/api/v1/integrations",
            json=_http_body(label="insecure", endpoint="http://evil.example.test/mcp"),
            headers=_headers(client),
        )
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "endpoint_not_allowed"
        arbitrary = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="arbitrary", endpoint="https://other.example.test/mcp"
            ),
            headers=_headers(client),
        )
        assert arbitrary.status_code == 201
        assert arbitrary.json()["endpoint"] == "https://other.example.test/mcp"
        first = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert first.status_code == 201
        duplicate = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "integration_label_conflict"


def test_integration_private_https_endpoint_discovery_and_metadata_block() -> None:
    owner_id = uuid4()

    async def resolve(host: str, port: int) -> set[str]:
        del port
        if host == "private.example.test":
            return {"192.168.1.50"}
        return {"93.184.216.34"}

    requests: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        body = json.loads(request.content)
        method = body.get("method")
        request_id = body.get("id")
        if method == "server/discover":
            result: dict[str, object] = {
                "resultType": "complete",
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}},
                "ttlMs": 0,
                "cacheScope": "private",
            }
        elif method == "tools/list":
            result = {
                "resultType": "complete",
                "tools": [
                    {
                        "name": "status",
                        "description": "read",
                        "inputSchema": {"type": "object"},
                    }
                ],
                "ttlMs": 0,
                "cacheScope": "private",
            }
        elif method == "widgets/list":
            result = {"resultType": "complete", "widgets": []}
        else:
            raise AssertionError(f"unexpected method {method}")
        return httpx2.Response(
            200,
            json={"jsonrpc": "2.0", "id": request_id, "result": result},
        )

    manager = MCPManager(
        InMemoryIntegrationStore(),
        transport_factory=lambda integration, secret: build_transport(
            integration,
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
            validator=SafeDestinationValidator(resolve_ips=resolve),
        ),
    )
    with _client_for_manager(manager, owner_id) as client:
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="private",
                endpoint="https://private.example.test/mcp",
            ),
            headers=_headers(client),
        )
        assert created.status_code == 201, created.text
        integration_id = created.json()["id"]
        tools = client.get(f"/api/v1/integrations/{integration_id}/tools")
        assert [item["name"] for item in tools.json()["items"]] == ["status"]
        before_refresh = len(requests)
        refreshed = client.post(
            f"/api/v1/integrations/{integration_id}/refresh",
            headers=_headers(client),
        )
        assert refreshed.status_code == 200
        assert len(requests) > before_refresh

        loopback = client.post(
            "/api/v1/integrations",
            json=_http_body(label="loopback", endpoint="https://127.0.0.1/mcp"),
            headers=_headers(client),
        )
        assert loopback.status_code == 201, loopback.text
        loopback_id = loopback.json()["id"]
        updated = client.patch(
            f"/api/v1/integrations/{loopback_id}",
            json={"endpoint": "https://private.example.test/mcp"},
            headers=_headers(client),
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["endpoint"] == "https://private.example.test/mcp"

        before_blocked = len(requests)
        blocked = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="metadata", endpoint="https://169.254.169.254/mcp"
            ),
            headers=_headers(client),
        )
        assert blocked.status_code == 503
        assert blocked.json()["code"] == "discovery_failed"
        assert len(requests) == before_blocked
        labels = [item["label"] for item in client.get("/api/v1/integrations").json()["items"]]
        assert "metadata" in labels

        insecure = client.post(
            "/api/v1/integrations",
            json=_http_body(label="insecure", endpoint="http://127.0.0.1/mcp"),
            headers=_headers(client),
        )
        assert insecure.status_code == 422
        assert insecure.json()["code"] == "endpoint_not_allowed"


def test_http_auth_secret_is_write_only_and_validated() -> None:
    client, _owner = _app()
    with client:
        secret = "mcp-e2e-secret-never-echo"
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(auth_type="bearer", secret=secret),
            headers=_headers(client),
        )
        assert created.status_code == 201
        body = created.json()
        assert body["auth_type"] == "bearer"
        assert body["secret_ref"] == f"secret://mcp/{body['id']}"
        assert body["has_secret"] is True
        assert secret not in created.text
        listed = client.get("/api/v1/integrations")
        assert secret not in listed.text
        # Missing secret is rejected before storage for non-OAuth2 auth.
        missing = client.post(
            "/api/v1/integrations",
            json=_http_body(label="missing-secret", auth_type="bearer"),
            headers=_headers(client),
        )
        assert missing.status_code == 422
        # Header auth requires a header name; updating to header without one fails.
        patched = client.patch(
            f"/api/v1/integrations/{body['id']}",
            json={"auth_type": "header"},
            headers=_headers(client),
        )
        assert patched.status_code == 422
        assert patched.json()["code"] == "auth_header_required"
        header = client.patch(
            f"/api/v1/integrations/{body['id']}",
            json={"auth_type": "header", "auth_header": "X-API-Key"},
            headers=_headers(client),
        )
        assert header.status_code == 200
        assert header.json()["auth_header"] == "X-API-Key"
        # Rotating the secret keeps it write-only.
        rotated = "mcp-rotated-secret"
        patched_secret = client.patch(
            f"/api/v1/integrations/{body['id']}",
            json={"secret": rotated},
            headers=_headers(client),
        )
        assert patched_secret.status_code == 200
        assert rotated not in patched_secret.text
        # OAuth2 token URL must be HTTPS; any public HTTPS host is accepted.
        insecure_oauth = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="oauth-insecure",
                auth_type="oauth2",
                secret="client-secret",
                oauth2_token_url="http://auth.example.test/token",
                oauth2_client_id="client-id",
            ),
            headers=_headers(client),
        )
        assert insecure_oauth.status_code == 422
        oauth = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="oauth",
                auth_type="oauth2",
                secret="client-secret",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
            ),
            headers=_headers(client),
        )
        assert oauth.status_code == 201
        assert oauth.json()["oauth2_token_url"] == "https://auth.example.test/token"


def test_http_oauth2_blank_fields_auto_discover_metadata_and_client() -> None:
    async def oauth_handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
            return httpx2.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer resource_metadata="https://'
                        f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                        '", scope="mcp.read"'
                    )
                },
            )
        if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
            return httpx2.Response(
                200,
                json={
                    "resource": f"https://{HTTP_HOST}/mcp",
                    "authorization_servers": ["https://auth.example.test"],
                    "scopes_supported": ["mcp.read", "mcp.write"],
                },
            )
        if url == "https://auth.example.test/.well-known/oauth-authorization-server":
            return httpx2.Response(
                200,
                json={
                    "issuer": "https://auth.example.test",
                    "token_endpoint": "https://auth.example.test/token",
                    "registration_endpoint": "https://auth.example.test/register",
                    "grant_types_supported": ["client_credentials"],
                },
            )
        if url == "https://auth.example.test/register":
            return httpx2.Response(
                201,
                json={"client_id": "auto-client", "client_secret": "auto-secret"},
            )
        return httpx2.Response(404)

    client, _owner, _store, _manager = _app_with_store(
        oauth_transport=httpx2.MockTransport(oauth_handler)
    )
    with client:
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(label="auto-oauth", auth_type="oauth2"),
            headers=_headers(client),
        )
        assert created.status_code == 201
        body = created.json()
        assert body["oauth2_token_url"] == "https://auth.example.test/token"
        assert body["oauth2_client_id"] == "auto-client"
        assert body["oauth2_scope"] == "mcp.read"
        assert body["has_secret"] is True
        assert "auto-secret" not in created.text


def test_oauth_client_metadata_document_uses_configured_origin() -> None:
    with TestClient(create_app(origin="https://app.example.test")) as client:
        response = client.get("/api/v1/integrations/oauth/client-metadata")
        assert response.status_code == 200
        body = response.json()
        assert (
            body["client_id"]
            == "https://app.example.test/api/v1/integrations/oauth/client-metadata"
        )
        assert body["client_name"] == "PDA"
        assert body["client_uri"] == "https://app.example.test"
        assert body["redirect_uris"] == [
            "https://app.example.test/api/v1/integrations/oauth/callback"
        ]
        assert body["grant_types"] == ["authorization_code", "refresh_token"]
        assert body["response_types"] == ["code"]
        assert body["token_endpoint_auth_method"] == "none"
        assert body["application_type"] == "web"


def test_oauth2_authorization_code_start_and_invalid_callback() -> None:
    client, _owner = _app()
    with client:
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="oauth-code",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                enabled=False,
            ),
            headers=_headers(client),
        )
        assert created.status_code == 201
        body = created.json()
        assert body["oauth2_flow"] == "authorization_code"
        assert body["oauth2_authorization_url"] == "https://auth.example.test/authorize"
        assert body["has_secret"] is False

        started = client.post(
            f"/api/v1/integrations/{body['id']}/oauth/authorize",
            headers=_headers(client),
        )
        assert started.status_code == 200
        authorization = started.json()
        assert "response_type=code" in authorization["authorization_url"]
        assert "code_challenge_method=S256" in authorization["authorization_url"]
        assert authorization["redirect_uri"].endswith(
            "/api/v1/integrations/oauth/callback"
        )

        callback = client.get(
            "/api/v1/integrations/oauth/callback?code=x&state=bad",
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert "oauth=error" in callback.headers["location"]
        assert "oauth_state_invalid" in callback.headers["location"]


def test_oauth2_callback_completes_cross_site_redirect_without_owner_session() -> None:
    token_requests: list[httpx2.Request] = []

    async def oauth_handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://auth.example.test/token":
            token_requests.append(request)
            return httpx2.Response(
                200,
                json={
                    "access_token": "access-1",
                    "refresh_token": "refresh-1",
                    "expires_in": 3600,
                },
            )
        return httpx2.Response(404)

    client, owner_id, store, manager = _app_with_store(
        oauth_transport=httpx2.MockTransport(oauth_handler)
    )
    with client:
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="oauth-code",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                enabled=False,
            ),
            headers=_headers(client),
        )
        assert created.status_code == 201
        integration_id = created.json()["id"]
        started = client.post(
            f"/api/v1/integrations/{integration_id}/oauth/authorize",
            headers=_headers(client),
        )
        assert started.status_code == 200
        authorization = started.json()
        state = parse_qs(urlsplit(authorization["authorization_url"]).query)["state"][0]

    async def deny(request: Request):
        del request
        raise HTTPException(status_code=401)

    anonymous_app = create_app(authorize=deny, origin=ORIGIN)
    install_integrations(anonymous_app, deny, manager=manager)
    with TestClient(anonymous_app, base_url=ORIGIN) as anonymous:
        denied = anonymous.get(
            "/api/v1/integrations/oauth/callback?error=access_denied&state=whatever",
            headers={"Sec-Fetch-Site": "cross-site"},
            follow_redirects=False,
        )
        assert denied.status_code == 303
        assert denied.headers["location"] == "/settings/integrations?oauth=error"

        invalid = anonymous.get(
            "/api/v1/integrations/oauth/callback?code=code-1&state=unknown",
            headers={"Sec-Fetch-Site": "cross-site"},
            follow_redirects=False,
        )
        assert invalid.status_code == 303
        assert "oauth=error" in invalid.headers["location"]
        assert "oauth_state_invalid" in invalid.headers["location"]
        assert token_requests == []

        callback = anonymous.get(
            f"/api/v1/integrations/oauth/callback?code=code-1&state={state}",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Dest": "document",
            },
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert callback.headers["location"] == "/settings/integrations?oauth=success"

    assert len(token_requests) == 1
    blob = json.loads(
        asyncio.run(store.get_secret(owner_id, UUID(integration_id))) or "{}"
    )
    assert blob["access_token"] == "access-1"
    assert blob["refresh_token"] == "refresh-1"


def test_oauth_authorize_redirect_uri_uses_configured_origin_and_matches_cimd() -> None:
    owner_id = uuid4()

    async def authorize(request: Request) -> UUID:
        del request
        return owner_id

    async def oauth_handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(404)

    store = InMemoryIntegrationStore()
    manager = MCPManager(
        store,
        oauth_http_transport=httpx2.MockTransport(oauth_handler),
        validator=_public_validator(),
    )
    app = FastAPI()
    app.state.origin = "https://app.example.test"
    install_integrations(app, authorize, manager=manager)
    with TestClient(app, base_url="http://internal.test") as client:
        created = client.post(
            "/api/v1/integrations",
            json=_http_body(
                label="oauth-origin",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                enabled=False,
            ),
            headers={"Origin": "https://other.example.test"},
        )
        assert created.status_code == 201
        started = client.post(
            f"/api/v1/integrations/{created.json()['id']}/oauth/authorize",
            headers={"Origin": "https://other.example.test"},
        )
        assert started.status_code == 200
        redirect_uri = started.json()["redirect_uri"]
        assert (
            redirect_uri
            == "https://app.example.test/api/v1/integrations/oauth/callback"
        )
        metadata = client.get("/api/v1/integrations/oauth/client-metadata")
        assert metadata.status_code == 200
        assert metadata.json()["redirect_uris"] == [redirect_uri]


def test_stdio_cwd_must_be_allowlisted() -> None:
    client, _owner = _app()
    with client:
        body = {
            "label": "local",
            "kind": "mcp_stdio",
            "command": "python",
            "args": ["-m", "server"],
            "cwd": "/etc",
        }
        rejected = client.post(
            "/api/v1/integrations", json=body, headers=_headers(client)
        )
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "cwd_not_allowed"
        body["cwd"] = "/srv/mcp"
        accepted = client.post(
            "/api/v1/integrations", json=body, headers=_headers(client)
        )
        assert accepted.status_code == 201
        assert accepted.json()["cwd"] == "/srv/mcp"


def test_integration_manifest_refresh_rediscovers_tools_and_widgets() -> None:
    discovered_tools: list[dict[str, object]] = [
        {"inputSchema": {"type": "object"}, "name": "status", "description": "read"}
    ]
    discovered_widgets: list[dict[str, object]] = [
        {
            "widget_id": "server-card",
            "mode": "template",
            "template": "<p>{{ state }}</p>",
        }
    ]
    client, _owner, _store, manager = _app_with_store(
        discovered_widgets, discovered_tools
    )

    with client:
        created = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert created.status_code == 201
        integration_id = created.json()["id"]

        discovered_tools[:] = [
            {
                "inputSchema": {"type": "object"},
                "name": "metrics",
                "description": "read",
            }
        ]
        discovered_widgets[:] = [
            {
                "widget_id": "server-card-2",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
            }
        ]
        assert (
            client.post(f"/api/v1/integrations/{integration_id}/refresh").status_code
            == 403
        )
        refreshed = client.post(
            f"/api/v1/integrations/{integration_id}/refresh",
            headers=_headers(client),
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["id"] == integration_id
        assert [
            tool["name"]
            for tool in client.get(
                f"/api/v1/integrations/{integration_id}/tools"
            ).json()["items"]
        ] == ["metrics"]
        assert [
            widget["widget_id"]
            for widget in client.get(
                f"/api/v1/integrations/{integration_id}/widgets"
            ).json()["items"]
        ] == ["server-card-2"]

        async def failing_discover(integration, config):
            raise RuntimeError("unreachable")

        manager.discover = failing_discover
        failed = client.post(
            f"/api/v1/integrations/{integration_id}/refresh",
            headers=_headers(client),
        )
        assert failed.status_code == 503
        assert failed.json()["code"] == "discovery_failed"
        assert [
            tool["name"]
            for tool in client.get(
                f"/api/v1/integrations/{integration_id}/tools"
            ).json()["items"]
        ] == ["metrics"]

        disabled = client.post(
            "/api/v1/integrations",
            json=_http_body(label="disabled", enabled=False),
            headers=_headers(client),
        )
        assert disabled.status_code == 201
        disabled_refresh = client.post(
            f"/api/v1/integrations/{disabled.json()['id']}/refresh",
            headers=_headers(client),
        )
        assert disabled_refresh.status_code == 409
        assert disabled_refresh.json()["code"] == "integration_disabled"

        missing = client.post(
            f"/api/v1/integrations/{uuid4()}/refresh",
            headers=_headers(client),
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "integration_missing"


def test_integration_discovery_transport_error_returns_503_discovery_failed() -> None:
    class FailingTransport:
        async def list_tools(self) -> list[dict[str, object]]:
            raise TransportUnavailable("server_error")

        async def list_widgets(self) -> list[dict[str, object]]:
            return []

        async def call_tool(
            self, name: str, arguments: dict[str, object]
        ) -> dict[str, object]:
            raise AssertionError("not dispatched")

    owner_id = uuid4()
    manager = MCPManager(
        InMemoryIntegrationStore(),
        transport_factory=lambda _, _secret: FailingTransport(),
    )
    with _client_for_manager(manager, owner_id) as client:
        created = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert created.status_code == 503
        assert created.json()["code"] == "discovery_failed"


def test_integration_writes_require_origin() -> None:
    client, _owner = _app()
    with client:
        assert client.post("/api/v1/integrations", json=_http_body()).status_code == 403


def test_integration_api_exposes_prompts_resources_and_templates() -> None:
    client, _owner, _store, _manager = _app_with_store(
        prompt_definitions=[
            {
                "name": "review",
                "title": "Code review",
                "description": "Review code",
                "arguments": [
                    {"name": "code", "description": "Code", "required": True}
                ],
            }
        ],
        resource_definitions=[
            {
                "uri": "contained://servers",
                "name": "Managed servers",
                "description": "Server list",
                "mimeType": "application/json",
            }
        ],
        resource_template_definitions=[
            {
                "uriTemplate": "contained://servers/{name}",
                "name": "Server detail",
                "mimeType": "application/json",
            }
        ],
    )
    with client:
        created = client.post(
            "/api/v1/integrations", json=_http_body(), headers=_headers(client)
        )
        assert created.status_code == 201
        integration_id = created.json()["id"]
        prompts = client.get(
            f"/api/v1/integrations/{integration_id}/prompts"
        )
        assert prompts.status_code == 200
        prompt_items = prompts.json()["items"]
        assert [item["name"] for item in prompt_items] == ["review"]
        assert prompt_items[0]["arguments"] == [
            {"name": "code", "description": "Code", "required": True}
        ]
        resources = client.get(
            f"/api/v1/integrations/{integration_id}/resources"
        )
        assert resources.status_code == 200
        resource_body = resources.json()
        assert [item["uri"] for item in resource_body["items"]] == [
            "contained://servers"
        ]
        assert [item["uri_template"] for item in resource_body["templates"]] == [
            "contained://servers/{name}"
        ]
        # Disabled integrations return empty primitive lists.
        updated = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json={"enabled": False},
            headers=_headers(client),
        )
        assert updated.status_code == 200
        assert (
            client.get(f"/api/v1/integrations/{integration_id}/prompts").json()[
                "items"
            ]
            == []
        )
        disabled_resources = client.get(
            f"/api/v1/integrations/{integration_id}/resources"
        ).json()
        assert disabled_resources == {"items": [], "templates": []}
