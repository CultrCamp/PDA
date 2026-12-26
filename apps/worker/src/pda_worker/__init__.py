"""Durable agent execution and independent notification worker."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pda_worker.proactive import (
        BriefingItem,
        BriefingSourceCollector,
        DeterministicFallbackComposer,
        ProactiveJobPayload,
        ProactiveRuntime,
        ProactiveSpecialistExecutor,
        cancel_pending_proactive_jobs,
    )
    from pda_worker.reconciler import SlotReconciler
    from pda_worker.runtime import (
        DynamicAgentWorker,
        LLMBundle,
        build_llm_bundle_from_provider_store,
    )
    from pda_worker.specialist import SpecialistWorker

_EXPORTS: dict[str, tuple[str, str]] = {
    "BriefingItem": ("pda_worker.proactive", "BriefingItem"),
    "BriefingSourceCollector": ("pda_worker.proactive", "BriefingSourceCollector"),
    "DeterministicFallbackComposer": (
        "pda_worker.proactive",
        "DeterministicFallbackComposer",
    ),
    "DynamicAgentWorker": ("pda_worker.runtime", "DynamicAgentWorker"),
    "LLMBundle": ("pda_worker.runtime", "LLMBundle"),
    "ProactiveJobPayload": ("pda_worker.proactive", "ProactiveJobPayload"),
    "ProactiveRuntime": ("pda_worker.proactive", "ProactiveRuntime"),
    "ProactiveSpecialistExecutor": (
        "pda_worker.proactive",
        "ProactiveSpecialistExecutor",
    ),
    "SlotReconciler": ("pda_worker.reconciler", "SlotReconciler"),
    "SpecialistWorker": ("pda_worker.specialist", "SpecialistWorker"),
    "build_llm_bundle_from_provider_store": (
        "pda_worker.runtime",
        "build_llm_bundle_from_provider_store",
    ),
    "cancel_pending_proactive_jobs": (
        "pda_worker.proactive",
        "cancel_pending_proactive_jobs",
    ),
}

__all__ = [
    "BriefingItem",
    "BriefingSourceCollector",
    "DeterministicFallbackComposer",
    "DynamicAgentWorker",
    "LLMBundle",
    "ProactiveJobPayload",
    "ProactiveRuntime",
    "ProactiveSpecialistExecutor",
    "SlotReconciler",
    "SpecialistWorker",
    "build_llm_bundle_from_provider_store",
    "cancel_pending_proactive_jobs",
]


def __getattr__(name: str) -> Any:
    """Import agent runtime exports lazily so lightweight CLIs stay isolated."""
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    module = import_module(module_name)
    value = getattr(module, attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
