"""Owner-only diagnostic context capture API (ADR-032 / FR-13)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from pda_persistence.context_capture import (
    CaptureConfigView,
    CaptureDeleteResultView,
    CaptureExportView,
    CaptureStepsView,
    CaptureStepView,
    CaptureStorageSummaryView,
    CaptureStreamPage,
    ContextCaptureUnavailable,
    PostgresContextCapture,
)
from pda_providers.capture import CaptureStreamKind

type Authorize = Callable[[Request], Awaitable[UUID]]


class CaptureConfigInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    retention_days: int
    expected_version: int | None = Field(default=None, ge=0)


def _trace_id(request: Request) -> UUID | str | None:
    value = getattr(request.state, "trace_id", None)
    if isinstance(value, (UUID, str)):
        return value
    return None


def _export_filename(
    kind: CaptureStreamKind,
    stream_id: UUID,
    exported_at: datetime,
    *,
    redacted: bool,
) -> str:
    date = exported_at.astimezone(UTC).strftime("%Y%m%d")
    mode = "redacted" if redacted else "raw"
    return f"context-{kind}-{stream_id}-{date}-{mode}.json"


def install_diagnostics(app: FastAPI, owner: Authorize) -> None:
    Owner = Annotated[UUID, Depends(owner)]

    def store(request: Request) -> PostgresContextCapture:
        value = getattr(request.app.state, "context_capture", None)
        if value is None:
            raise ContextCaptureUnavailable("store_not_configured")
        return value

    @app.get("/api/v1/diagnostics/context/settings")
    async def context_settings(request: Request, owner_id: Owner) -> CaptureConfigView:
        return await store(request).get_settings(owner_id)

    @app.put("/api/v1/diagnostics/context/settings")
    async def update_context_settings(
        request: Request,
        body: CaptureConfigInput,
        owner_id: Owner,
    ) -> CaptureConfigView:
        return await store(request).update_settings(
            owner_id,
            enabled=body.enabled,
            retention_days=body.retention_days,
            expected_version=body.expected_version,
            trace_id=_trace_id(request),
        )

    @app.get("/api/v1/diagnostics/context/summary")
    async def context_summary(
        request: Request, owner_id: Owner
    ) -> CaptureStorageSummaryView:
        return await store(request).storage_summary(owner_id)

    @app.delete("/api/v1/diagnostics/context/captures")
    async def delete_context_captures(
        request: Request, owner_id: Owner
    ) -> CaptureDeleteResultView:
        return await store(request).delete_all(owner_id, trace_id=_trace_id(request))

    @app.get("/api/v1/diagnostics/context/streams")
    async def context_streams(
        request: Request,
        owner_id: Owner,
        kind: CaptureStreamKind | None = None,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> CaptureStreamPage:
        return await store(request).streams(
            owner_id, kind=kind, limit=limit, after=after
        )

    @app.get("/api/v1/diagnostics/context/streams/{stream_kind}/{stream_id}/steps")
    async def context_steps(
        request: Request,
        stream_kind: CaptureStreamKind,
        stream_id: UUID,
        owner_id: Owner,
        include_bodies: bool = False,
    ) -> CaptureStepsView:
        return await store(request).steps(
            owner_id,
            stream_kind,
            stream_id,
            include_bodies=include_bodies,
        )

    @app.get(
        "/api/v1/diagnostics/context/streams/{stream_kind}/{stream_id}/steps/{step_id}"
    )
    async def context_step(
        request: Request,
        stream_kind: CaptureStreamKind,
        stream_id: UUID,
        step_id: UUID,
        owner_id: Owner,
    ) -> CaptureStepView:
        return await store(request).step(
            owner_id,
            stream_kind,
            stream_id,
            step_id,
            include_bodies=True,
        )

    @app.get("/api/v1/diagnostics/context/streams/{stream_kind}/{stream_id}/export")
    async def context_export(
        request: Request,
        stream_kind: CaptureStreamKind,
        stream_id: UUID,
        owner_id: Owner,
        redacted: bool = False,
    ) -> Response:
        export: CaptureExportView = await store(request).export(
            owner_id,
            stream_kind,
            stream_id,
            redacted=redacted,
            trace_id=request.state.trace_id,
        )
        filename = _export_filename(
            stream_kind,
            stream_id,
            export.exported_at,
            redacted=export.redacted,
        )
        return Response(
            content=export.model_dump_json(indent=2).encode("utf-8"),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
