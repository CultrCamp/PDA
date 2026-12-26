"""Server-only Vision source selection for camera/screen frame analysis (FR-17, #34)."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import FastAPI

from pda_providers.vision import VisionProvider
from pda_worker.runtime import build_vision_from_provider_store


@dataclass(frozen=True, slots=True)
class VisionProviderTarget:
    provider: VisionProvider
    model: str


async def resolve_vision_target(
    app: FastAPI, owner_id: UUID
) -> VisionProviderTarget | None:
    """Resolve the injected test/runtime Vision provider or the owner's configured one.

    Returns ``None`` when no usable Vision provider/model is configured. Details such
    as provider endpoints, keys and models never leave the server.
    """
    injected = getattr(app.state, "vision_provider", None)
    if injected is not None:
        model = getattr(app.state, "vision_model", "") or ""
        if not isinstance(model, str) or not model.strip():
            try:
                capabilities = await injected.capabilities()
                model = capabilities.model
            except Exception:  # noqa: BLE001 - optional capability; treat as unavailable.
                return None
        if not isinstance(model, str) or not model.strip():
            return None
        return VisionProviderTarget(provider=injected, model=model)

    store = getattr(app.state, "providers_store", None)
    if store is None:
        return None
    try:
        resolved = await build_vision_from_provider_store(
            store,
            owner_id,
            transport=getattr(app.state, "providers_transport", None),
        )
    except Exception:  # noqa: BLE001 - vision is optional; unavailability is explicit.
        return None
    if resolved is None:
        return None
    provider, model = resolved
    if not isinstance(model, str) or not model.strip():
        return None
    return VisionProviderTarget(provider=provider, model=model)
