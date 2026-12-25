"""Server-derived principals for bounded internal agent roles (FR-06/16)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pda_security.tools import Principal

# Mirrors pda_agents.AgentRole values without coupling security to prompt assets.
# The owner role is never valid for an internal agent principal.
AGENT_ROLE_NAMES: frozenset[str] = frozenset(
    {
        "main",
        "infrastructure",
        "secretary",
        "research",
        "memory",
        "emotion",
        "proactive",
    }
)


def agent_principal(
    owner_id: UUID,
    *,
    role: str,
    mode: Literal["enforce", "disabled"] = "enforce",
    authenticated: bool = True,
) -> Principal:
    """Build the fixed child-role principal for an internal agent step.

    Parent/owner privileges are never inherited: the caller supplies only the
    role resolved from the server manifest, and the principal is marked as an
    agent source with no user session.
    """
    if not isinstance(role, str) or role not in AGENT_ROLE_NAMES:
        raise ValueError(f"unregistered agent role: {role!r}")
    return Principal(
        owner_id=owner_id,
        session_id=None,
        mode=mode,
        authenticated=authenticated,
        role=role,
        source="agent",
    )
