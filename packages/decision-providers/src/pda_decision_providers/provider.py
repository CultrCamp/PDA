"""Common decision provider adapter contract (ADR-022, requirements §2.2)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pda_decision_providers.model import (
    CanonicalDecisionAudit,
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    ProviderHealthStatus,
)


class DecisionProviderAdapter(Protocol):
    provider_id: str

    async def evaluate(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse: ...

    async def batch_evaluate(
        self, requests: list[CanonicalDecisionRequest]
    ) -> list[CanonicalDecisionResponse]: ...

    async def get_decision(self, decision_id: str) -> CanonicalDecisionAudit: ...

    async def health_check(self) -> ProviderHealthStatus: ...


@runtime_checkable
class FailoverAwareProvider(Protocol):
    """Optional capability: expose failover and shadow routing targets."""

    def secondary_provider_id(self) -> str | None: ...

    def shadow_provider_id(self) -> str | None: ...
