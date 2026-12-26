"""Durable agent execution and independent notification worker."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pda_worker.reconciler import SlotReconciler
    from pda_worker.runtime import (
        DynamicAgentWorker,
        LLMBundle,
        build_llm_bundle_from_provider_store,
    )
    from pda_worker.specialist import SpecialistWorker

_EXPORTS: dict[str, tuple[str, str]] = {
    "DynamicAgentWorker": ("pda_worker.runtime", "DynamicAgentWorker"),
    "LLMBundle": ("pda_worker.runtime", "LLMBundle"),
    "SlotReconciler": ("pda_worker.reconciler", "SlotReconciler"),
    "SpecialistWorker": ("pda_worker.specialist", "SpecialistWorker"),
    "build_llm_bundle_from_provider_store": (
        "pda_worker.runtime",
        "build_llm_bundle_from_provider_store",
    ),
}

__all__ = [
    "DynamicAgentWorker",
    "LLMBundle",
    "SlotReconciler",
    "SpecialistWorker",
    "build_llm_bundle_from_provider_store",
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
