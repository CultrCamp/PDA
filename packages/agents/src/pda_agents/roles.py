"""Internal agent roles that extend the single Main persona."""

from enum import StrEnum


class AgentRole(StrEnum):
    MAIN = "main"
    INFRASTRUCTURE = "infrastructure"
    SECRETARY = "secretary"
    RESEARCH = "research"
    MEMORY = "memory"
    EMOTION = "emotion"
    PROACTIVE = "proactive"


AGENT_ROLES: tuple[AgentRole, ...] = tuple(AgentRole)
SPECIALIST_ROLES: tuple[AgentRole, ...] = tuple(
    role for role in AGENT_ROLES if role is not AgentRole.MAIN
)


class UnknownAgentRole(Exception):
    code = "UNKNOWN_AGENT_ROLE"


def coerce_role(value: AgentRole | str) -> AgentRole:
    if isinstance(value, AgentRole):
        return value
    try:
        return AgentRole(value)
    except (TypeError, ValueError) as error:
        raise UnknownAgentRole(f"unknown agent role: {value!r}") from error
