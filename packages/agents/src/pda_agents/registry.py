"""Registry of role manifests and prompt assets."""

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from pda_agents.manifest import DEFAULT_RESOURCES, load_manifest
from pda_agents.roles import (
    AGENT_ROLES,
    AgentRole,
    UnknownAgentRole,
    coerce_role,
)
from pda_agents.schemas import AgentManifest


class AgentManifestRegistry:
    def __init__(self, manifests: Mapping[AgentRole, AgentManifest]) -> None:
        self._manifests = dict(manifests)

    @classmethod
    def load_default(cls) -> AgentManifestRegistry:
        return cls.load_from(DEFAULT_RESOURCES)

    @classmethod
    def load_from(cls, resources: Path) -> AgentManifestRegistry:
        manifests = {
            role: load_manifest(role, resources=resources) for role in AGENT_ROLES
        }
        return cls(manifests)

    def get(self, role: AgentRole | str) -> AgentManifest:
        resolved = coerce_role(role)
        try:
            return self._manifests[resolved]
        except KeyError as error:
            raise UnknownAgentRole(
                f"manifest not loaded for role: {resolved.value}"
            ) from error

    def prompt(self, role: AgentRole | str) -> str:
        return self.get(role).prompt_text

    def prompt_bytes(self, role: AgentRole | str) -> bytes:
        return self.get(role).prompt_bytes

    def manifests(self) -> Mapping[AgentRole, AgentManifest]:
        return MappingProxyType(self._manifests)


__all__ = ["AgentManifestRegistry", "UnknownAgentRole"]
