"""Agent principal and allowlist redaction contracts (FR-06/16)."""

from __future__ import annotations

import copy
from uuid import uuid4

import pytest
from pydantic import JsonValue

from pda_persistence.tools import MemoryToolStore
from pda_security import agent_principal, redact_allowlisted, redact_tool_result
from pda_security.roles import AGENT_ROLE_NAMES
from pda_security.service import ToolService
from pda_security.tools import (
    Principal,
    ToolAudit,
    ToolRegistry,
    Trace,
)


def test_agent_principal_sets_agent_source_and_role() -> None:
    owner = uuid4()

    principal = agent_principal(owner, role="secretary", mode="enforce")

    assert isinstance(principal, Principal)
    assert principal.owner_id == owner
    assert principal.role == "secretary"
    assert principal.source == "agent"
    assert principal.session_id is None
    assert principal.mode == "enforce"
    assert principal.authenticated is True

    disabled = agent_principal(
        owner, role="research", mode="disabled", authenticated=False
    )
    assert disabled.mode == "disabled"
    assert disabled.authenticated is False
    assert disabled.source == "agent"
    assert disabled.role == "research"


def test_agent_principal_rejects_owner_and_unknown_roles() -> None:
    owner = uuid4()

    assert "owner" not in AGENT_ROLE_NAMES
    with pytest.raises(ValueError):
        agent_principal(owner, role="owner")
    with pytest.raises(ValueError):
        agent_principal(owner, role="not-a-role")
    with pytest.raises(ValueError):
        agent_principal(owner, role="")


def test_registered_agent_roles_match_agent_package() -> None:
    from pda_agents import AGENT_ROLES

    assert set(AGENT_ROLE_NAMES) == {role.value for role in AGENT_ROLES}


def test_redact_allowlisted_keeps_only_allowed_keys_recursively() -> None:
    value = {
        "keep": "visible",
        "secret": "hidden",
        "nested": {
            "keep": 1,
            "secret": 2,
            "deeper": [{"keep": True, "secret": "x"}, "plain", 3],
        },
        "list": [
            {"keep": "a", "drop": "b"},
            {"secret": "c"},
        ],
    }

    redacted = redact_allowlisted(value, {"keep", "nested", "deeper", "list"})

    assert redacted == {
        "keep": "visible",
        "nested": {
            "keep": 1,
            "deeper": [{"keep": True}, "plain", 3],
        },
        "list": [{"keep": "a"}, {}],
    }
    assert value["secret"] == "hidden"


def test_redact_tool_result_does_not_mutate_input() -> None:
    original: dict[str, JsonValue] = {
        "status": "ok",
        "content": "hello",
        "internal": {"token": "secret", "status": "leak"},
        "items": [{"content": "a", "token": "x"}, {"token": "y"}],
    }
    snapshot = copy.deepcopy(original)

    result = redact_tool_result(original, {"status", "content", "items"})

    assert original == snapshot
    assert result == {
        "status": "ok",
        "content": "hello",
        "items": [{"content": "a"}, {}],
    }
    assert result is not original
    result["status"] = "changed"
    assert original == snapshot


def test_redact_allowlisted_empty_allowlist_returns_empty_mapping() -> None:
    value = {"a": 1, "b": {"c": 2}, "d": [1, 2, {"e": 3}]}

    assert redact_allowlisted(value, set()) == {}
    assert redact_tool_result({"a": 1}, ()) == {}


def test_tool_audit_defaults_role_and_source_for_legacy_records() -> None:
    base = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "call_id": None,
        "trace": {
            "correlation_id": str(uuid4()),
            "request_id": str(uuid4()),
            "job_id": str(uuid4()),
        },
        "owner_id": str(uuid4()),
        "actor_id": None,
        "session_id": None,
        "mode": "disabled",
        "tool_id": "fixture",
        "resource_hash": None,
        "arguments_hash": None,
        "policy_version": 1,
        "event": "denied",
        "code": "tool_scope_denied",
        "at": 1.0,
    }
    legacy = ToolAudit.model_validate(base)
    assert legacy.schema_version == 1
    assert legacy.role == "owner"
    assert legacy.source == "user"

    current = ToolAudit.model_validate({**base, "schema_version": 2})
    assert current.schema_version == 2
    assert current.role == "owner"
    assert current.source == "user"


def test_tool_service_audit_records_principal_role_and_source() -> None:
    owner = uuid4()
    service = ToolService(MemoryToolStore(), ToolRegistry())
    principal = agent_principal(owner, role="secretary", mode="enforce")
    trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())

    audit = service.audit(
        principal,
        trace,
        "cal.read",
        "denied",
        "effect_policy_denied",
    )

    assert audit.role == "secretary"
    assert audit.source == "agent"
    assert audit.actor_id == owner

    disabled = agent_principal(
        owner, role="research", mode="disabled", authenticated=False
    )
    disabled_audit = service.audit(
        disabled,
        trace,
        "web.search",
        "denied",
        "effect_policy_denied",
    )
    assert disabled_audit.role == "research"
    assert disabled_audit.source == "agent"
    assert disabled_audit.actor_id is None
