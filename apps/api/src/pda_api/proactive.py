"""Proactive notification policy settings and user stop control (FR-05, FR-18).

The policy is versioned and user-editable. Stopping proactive notifications
disables the policy and cancels pending proactive scheduler jobs and delivery
queue entries with the fixed ``user_stop`` reason.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_api.server_locale import current_locale
from pda_notifications.proactive import (
    BriefingPolicy,
    ProactiveCategoryPolicy,
    ProactivePolicy,
    ProactiveSettingCategory,
    default_proactive_categories,
)
from pda_notifications.proactive_store import (
    InMemoryProactiveDeliveryStore,
    InMemoryProactivePolicyStore,
    InMemoryRecentActivityReader,
    ProactivePolicyConflict,
)
from pda_persistence.i18n import translate_server_message
from pda_persistence.proactive import ProactiveConflict, ProactiveUnavailable
from pda_worker.proactive import cancel_pending_proactive_jobs


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProactivePolicyInput(_Model):
    expected_version: int = Field(ge=0)
    enabled: bool = False
    briefings: BriefingPolicy = Field(default_factory=BriefingPolicy)
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = Field(
        default_factory=default_proactive_categories
    )
    daily_cap: int = Field(default=5, ge=0, le=50)
    recent_activity_minutes: int = Field(default=30, ge=0, le=1440)
    max_lateness_minutes: int = Field(default=60, ge=0, le=1440)

    @field_validator("categories", mode="before")
    @classmethod
    def _merge_categories(cls, value: Any) -> Any:
        defaults = default_proactive_categories()
        if value is None:
            return defaults
        if not isinstance(value, dict):
            raise TypeError("categories must be a mapping")
        unknown = [key for key in value if key not in defaults]
        if unknown:
            raise ValueError(
                f"unknown proactive category settings: {sorted(map(str, unknown))}"
            )
        merged: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = dict(defaults)
        for key, item in value.items():
            merged[key] = item
        return merged


class ProactivePolicyView(_Model):
    enabled: bool
    briefings: BriefingPolicy
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy]
    daily_cap: int
    recent_activity_minutes: int
    max_lateness_minutes: int
    version: int


class ProactiveStopInput(_Model):
    expected_version: int = Field(ge=0)


def _policy_view(policy: ProactivePolicy, version: int) -> ProactivePolicyView:
    return ProactivePolicyView(
        enabled=policy.enabled,
        briefings=policy.briefings,
        categories=policy.categories,
        daily_cap=policy.daily_cap,
        recent_activity_minutes=policy.recent_activity_minutes,
        max_lateness_minutes=policy.max_lateness_minutes,
        version=version,
    )


def _policy_store(request: Request) -> Any:
    return request.app.state.proactive_policy_store


_BRIEFING_CANCEL_FIELDS = (
    "morning_enabled",
    "morning_time",
    "evening_enabled",
    "evening_time",
    "opt_out",
    "consent",
)


def _category_allows(current: ProactiveCategoryPolicy) -> bool:
    return current.enabled and not current.opt_out and current.consent


def _should_cancel_pending(current: ProactivePolicy, saved: ProactivePolicy) -> bool:
    if current.enabled and not saved.enabled:
        return True
    if any(
        getattr(current.briefings, field) != getattr(saved.briefings, field)
        for field in _BRIEFING_CANCEL_FIELDS
    ):
        return True
    for key, saved_category in saved.categories.items():
        current_category = current.categories.get(key, ProactiveCategoryPolicy())
        if _category_allows(current_category) and not _category_allows(saved_category):
            return True
    return False


async def _cancel_pending(request: Request, owner_id: UUID) -> None:
    scheduler = getattr(request.app.state, "job_scheduler", None)
    store = getattr(request.app.state, "proactive_delivery_store", None)
    now = datetime.now(UTC)
    if scheduler is None:
        if store is not None:
            await store.cancel_pending(owner_id, now=now)
        return
    await cancel_pending_proactive_jobs(
        scheduler, owner_id, delivery_store=store, now=now
    )


def install_proactive(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    if getattr(app.state, "proactive_policy_store", None) is None:
        app.state.proactive_policy_store = InMemoryProactivePolicyStore()
    if getattr(app.state, "proactive_delivery_store", None) is None:
        app.state.proactive_delivery_store = InMemoryProactiveDeliveryStore()
    if getattr(app.state, "recent_activity", None) is None:
        app.state.recent_activity = InMemoryRecentActivityReader()

    def error_response(request: Request, status: int, code: str, message: str):
        from fastapi.responses import JSONResponse

        from pda_api.main import Error

        trace_id = getattr(request.state, "trace_id", uuid4())
        body = Error(code=code, message=message, trace_id=trace_id)
        return JSONResponse(body.model_dump(mode="json"), status_code=status)

    @app.exception_handler(ProactivePolicyConflict)
    async def proactive_policy_conflict(
        request: Request, _exc: ProactivePolicyConflict
    ):
        return error_response(
            request,
            409,
            "proactive_policy_conflict",
            translate_server_message(
                "proactive.policy_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(ProactiveConflict)
    async def proactive_conflict(request: Request, _exc: ProactiveConflict):
        return error_response(
            request,
            409,
            "proactive_policy_conflict",
            translate_server_message(
                "proactive.policy_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(ProactiveUnavailable)
    async def proactive_unavailable(request: Request, _exc: ProactiveUnavailable):
        return error_response(
            request,
            503,
            "proactive_unavailable",
            translate_server_message(
                "proactive.unavailable", current_locale(request.app)
            ),
        )

    Owner = Annotated[UUID, Depends(authorize)]

    @app.get("/api/v1/settings/proactive")
    async def proactive_policy(
        request: Request, owner_id: Owner
    ) -> ProactivePolicyView:
        policy, version = await _policy_store(request).get(owner_id)
        return _policy_view(policy, version)

    @app.put("/api/v1/settings/proactive")
    async def set_proactive_policy(
        request: Request, body: ProactivePolicyInput, owner_id: Owner
    ) -> ProactivePolicyView:
        store = _policy_store(request)
        current, _current_version = await store.get(owner_id)
        policy = ProactivePolicy(
            enabled=body.enabled,
            briefings=body.briefings,
            categories=body.categories,
            daily_cap=body.daily_cap,
            recent_activity_minutes=body.recent_activity_minutes,
            max_lateness_minutes=body.max_lateness_minutes,
        )
        saved, version = await store.set(
            owner_id,
            policy,
            expected_version=body.expected_version,
            now=datetime.now(UTC),
        )
        if _should_cancel_pending(current, saved):
            await _cancel_pending(request, owner_id)
        return _policy_view(saved, version)

    @app.post("/api/v1/proactive/stop")
    async def stop_proactive(
        request: Request, body: ProactiveStopInput, owner_id: Owner
    ) -> ProactivePolicyView:
        store = _policy_store(request)
        current, version = await store.get(owner_id)
        if version != body.expected_version:
            raise ProactivePolicyConflict("proactive_policy_conflict")
        policy = current.model_copy(update={"enabled": False})
        saved, saved_version = await store.set(
            owner_id,
            policy,
            expected_version=body.expected_version,
            now=datetime.now(UTC),
        )
        await _cancel_pending(request, owner_id)
        return _policy_view(saved, saved_version)
