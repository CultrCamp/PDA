"""Resolve authenticated source calls without trusting external tool descriptions."""

from uuid import UUID

from fastapi import FastAPI
from pydantic import TypeAdapter

from pda_api.mail_policy import MailPolicyBridge
from pda_mcp.model import IntegrationKind, IntegrationMissing
from pda_mcp.sources.server import tool_effect
from pda_memory.hybrid import HybridSearchQuery
from pda_memory.knowledge import ScopedSearchGrant
from pda_memory.model import MemoryArea
from pda_security.service import ToolService
from pda_security.tools import ToolError
from pda_worker.sources import (
    SourceBinding,
    SourceRuntime,
    read_profile,
    source_service,
)


def source_runtime(app: FastAPI, tools: ToolService) -> SourceRuntime:
    async def lookup(owner: UUID, collection: str, query: str) -> list[dict[str, str]]:
        area = TypeAdapter(MemoryArea).validate_python(collection)
        grant = ScopedSearchGrant.for_context(
            owner, areas=(area,), scope_mode="shared_only"
        )
        result = await app.state.hybrid_search.search(
            grant, HybridSearchQuery(text=query, max_results=8, max_token_budget=1200)
        )
        rows = []
        for hit in result.hits:
            if (
                hit.scope_kind != "owner_shared"
                or hit.character_id is not None
                or hit.area != area
            ):
                raise ValueError("knowledge_scope")
            rows.append(
                {
                    "collection": area,
                    "scope": "owner_shared",
                    "id": str(hit.document_id),
                    "title": hit.title,
                    "snippet": hit.text[:512],
                }
            )
        return rows

    bridge = tools.mail_send
    return SourceRuntime(
        ttl=tools.ttl,
        timeout=tools.timeout,
        authorize_mail=bridge.authorize_read
        if isinstance(bridge, MailPolicyBridge)
        else None,
        knowledge=lookup,
    )


async def owner_source_service(
    app: FastAPI, tools: ToolService, owner: UUID, tool_id: str
) -> ToolService:
    identifier, _, name = tool_id.partition(".")
    try:
        integration_id = UUID(identifier)
        tool_effect(name)
        manager = app.state.mcp_manager
        item = await manager.get(owner, integration_id)
    except ValueError, IntegrationMissing:
        raise ToolError("unknown_tool", 404) from None
    if (
        item.kind != IntegrationKind.MCP_STDIO
        or len(item.args) != 1
        or item.command not in manager.command_allowlist
    ):
        raise ToolError("unknown_tool", 404)
    profile = item.args[0]
    source = read_profile(profile)
    binding = SourceBinding(
        owner,
        item.id,
        name,
        frozenset({"owner"}),
        frozenset({source.resource}),
        profile,
    )
    return await source_service(
        manager, tools.store, binding, source_runtime(app, tools)
    )
