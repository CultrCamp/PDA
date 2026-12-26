"""Owner-only diagnostic context capture API (ADR-032 / FR-13)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response

from pda_persistence.context_capture import (
    CaptureExportView,
    CaptureStepsView,
    CaptureStepView,
    CaptureStreamPage,
    ContextCaptureUnavailable,
    PostgresContextCapture,
)
from pda_providers.capture import CaptureStreamKind

type Authorize = Callable[[Request], Awaitable[UUID]]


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
            raise ContextCaptureUnavailable
        return value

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
