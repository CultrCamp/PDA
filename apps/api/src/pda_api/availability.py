"""External dependency availability view (Issue #36).

Only already-configured endpoints are inspected. The response reports local
states and external reachability without exposing endpoint addresses, secrets
or diagnostic explanations.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response
from pydantic import BaseModel

from pda_api.emergency import journal_available_from_app
from pda_mcp.model import IntegrationKind

type Authorize = Callable[[Request], Awaitable[UUID]]
type ExternalKey = Literal["ai", "push", "idp", "mcp", "remote_access"]
type ExternalState = Literal["available", "unavailable", "unconfigured", "unknown"]
type LocalKey = Literal["checks", "alert", "journal"]
type LocalState = Literal["available", "unavailable"]
type AvailabilityProbe = Callable[[str], Awaitable[bool]]

AVAILABILITY_CACHE_TTL_SECONDS = 10.0
PROBE_TIMEOUT_SECONDS = 1.0


class AvailabilityView(BaseModel):
    external: dict[ExternalKey, ExternalState]
    local: dict[LocalKey, LocalState]
    auth: Literal["valid"]


@dataclass
class _AvailabilityCache:
    probe: AvailabilityProbe
    entries: dict[str, tuple[float, bool]] = field(default_factory=dict)


async def tcp_probe(url: str) -> bool:
    """Return whether a TCP connection to the configured endpoint succeeds."""
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname
        if not host or scheme not in {"http", "https", "ws", "wss"}:
            return False
        port = parts.port or (443 if scheme in {"https", "wss"} else 80)
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except OSError, TimeoutError, ValueError:
        return False
    writer.close()
    with suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), timeout=PROBE_TIMEOUT_SECONDS)
    return True


def clear_availability_cache(app: FastAPI) -> None:
    app.state.availability_cache = None


def _resolve_probe(app: FastAPI) -> AvailabilityProbe:
    probe = getattr(app.state, "availability_probe", None)
    return probe if callable(probe) else tcp_probe


def _resolve_cache(app: FastAPI, probe: AvailabilityProbe) -> _AvailabilityCache:
    cache = getattr(app.state, "availability_cache", None)
    if isinstance(cache, _AvailabilityCache) and cache.probe is probe:
        return cache
    cache = _AvailabilityCache(probe=probe)
    app.state.availability_cache = cache
    return cache


async def _probe_any(
    probe: AvailabilityProbe,
    urls: list[str],
    cache: _AvailabilityCache,
) -> bool:
    now = time.monotonic()
    pending: list[str] = []
    for url in dict.fromkeys(urls):
        entry = cache.entries.get(url)
        if entry is not None and entry[0] > now:
            if entry[1]:
                return True
            continue
        pending.append(url)
    if not pending:
        return False

    async def check(url: str) -> tuple[str, bool]:
        try:
            return url, bool(await probe(url))
        except Exception:  # noqa: BLE001 - probe failures mean unavailable.
            return url, False

    results = await asyncio.gather(*(check(url) for url in pending))
    expires_at = time.monotonic() + AVAILABILITY_CACHE_TTL_SECONDS
    reachable = False
    for url, ok in results:
        cache.entries[url] = (expires_at, ok)
        reachable = reachable or ok
    return reachable


async def _endpoint_state(
    probe: AvailabilityProbe,
    urls: list[str],
    cache: _AvailabilityCache,
) -> ExternalState:
    if not urls:
        return "unconfigured"
    return "available" if await _probe_any(probe, urls, cache) else "unavailable"


async def _ai_state(
    app: FastAPI,
    owner_id: UUID,
    probe: AvailabilityProbe,
    cache: _AvailabilityCache,
) -> ExternalState:
    store = getattr(app.state, "providers_store", None)
    if store is None:
        return "unconfigured"
    list_providers = getattr(store, "list_providers", None)
    if not callable(list_providers):
        return "unconfigured"
    try:
        providers = await list_providers(owner_id)
    except Exception:  # noqa: BLE001 - availability must not fail the request.
        return "unknown"
    urls: list[str] = []
    for item in providers:
        endpoint = getattr(item, "endpoint", None)
        capabilities = getattr(item, "capabilities", ()) or ()
        if (
            getattr(item, "enabled", False)
            and "llm" in capabilities
            and isinstance(endpoint, str)
            and endpoint
        ):
            urls.append(endpoint)
    return await _endpoint_state(probe, urls, cache)


async def _push_state(
    app: FastAPI,
    owner_id: UUID,
    probe: AvailabilityProbe,
    cache: _AvailabilityCache,
) -> ExternalState:
    dispatcher = getattr(app.state, "push_dispatcher", None)
    if dispatcher is None:
        return "unconfigured"
    configured = getattr(dispatcher, "configured", False)
    if callable(configured):
        try:
            configured = configured()
        except Exception:  # noqa: BLE001 - availability must not fail the request.
            configured = False
    if not configured:
        return "unconfigured"
    store = getattr(app.state, "notification_store", None)
    if store is None:
        return "unconfigured"
    list_subscriptions = getattr(store, "list_subscriptions", None)
    if not callable(list_subscriptions):
        return "unconfigured"
    try:
        subscriptions = await list_subscriptions(owner_id)
    except Exception:  # noqa: BLE001 - availability must not fail the request.
        return "unknown"
    urls: list[str] = []
    for item in subscriptions:
        endpoint = getattr(item, "endpoint", None)
        if getattr(item, "active", False) and isinstance(endpoint, str) and endpoint:
            urls.append(endpoint)
    return await _endpoint_state(probe, urls, cache)


async def _mcp_state(
    app: FastAPI,
    owner_id: UUID,
    probe: AvailabilityProbe,
    cache: _AvailabilityCache,
) -> ExternalState:
    manager = getattr(app.state, "mcp_manager", None)
    if manager is None:
        return "unconfigured"
    list_integrations = getattr(manager, "list_integrations", None)
    if not callable(list_integrations):
        return "unconfigured"
    try:
        integrations = await list_integrations(owner_id)
    except Exception:  # noqa: BLE001 - availability must not fail the request.
        return "unknown"
    urls: list[str] = []
    for item in integrations:
        kind = getattr(item, "kind", None)
        endpoint = getattr(item, "endpoint", None)
        is_http = getattr(kind, "value", kind) == IntegrationKind.MCP_HTTP.value
        if (
            getattr(item, "enabled", False)
            and is_http
            and isinstance(endpoint, str)
            and endpoint
        ):
            urls.append(endpoint)
    return await _endpoint_state(probe, urls, cache)


async def collect_availability(app: FastAPI, owner_id: UUID) -> AvailabilityView:
    probe = _resolve_probe(app)
    cache = _resolve_cache(app, probe)
    ai = await _ai_state(app, owner_id, probe, cache)
    push = await _push_state(app, owner_id, probe, cache)
    mcp = await _mcp_state(app, owner_id, probe, cache)
    external: dict[ExternalKey, ExternalState] = {
        "ai": ai,
        "push": push,
        "idp": "unconfigured",
        "mcp": mcp,
        "remote_access": "unknown",
    }
    local: dict[LocalKey, LocalState] = {
        "checks": "available",
        "alert": "available",
        "journal": ("available" if journal_available_from_app(app) else "unavailable"),
    }
    return AvailabilityView(external=external, local=local, auth="valid")


def install_availability(app: FastAPI, owner: Authorize) -> None:
    """Install ``GET /api/v1/ops/availability`` behind owner authentication."""

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/api/v1/ops/availability", response_model=AvailabilityView)
    async def ops_availability(
        request: Request,
        response: Response,
        owner_id: Owner,
    ) -> AvailabilityView:
        response.headers["Cache-Control"] = "no-store"
        return await collect_availability(request.app, owner_id)
