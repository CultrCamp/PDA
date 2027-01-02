"""Attachment upload, metadata, isolated download and deletion routes (FR-17)."""

from collections.abc import Awaitable, Callable
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from pda_api.server_locale import current_locale
from pda_attachments import (
    ATTACHMENT_ERROR_MESSAGES,
    DEFAULT_LIMITS,
    AttachmentError,
    allowed_format_views,
    parse_in_sandbox,
)
from pda_persistence.chat import AttachmentView
from pda_persistence.i18n import translate_server_message


class AttachmentLimitsView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_bytes: int
    max_per_message: int
    upload_ttl_seconds: int
    allowed: list[dict[str, object]]


class AttachmentListPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AttachmentView]


def content_disposition(filename: str) -> str:
    """Always force a download; never render untrusted attachment content inline."""
    fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in filename
    )
    if not fallback.strip("_ "):
        fallback = "attachment"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def localized_attachment_message(app: FastAPI, code: str) -> str:
    """Resolve an attachment error message in the active server locale."""
    locale = current_locale(app)
    key = f"attachment.{code}"
    message = translate_server_message(key, locale)
    if message != key:
        return message
    return ATTACHMENT_ERROR_MESSAGES.get(code, "첨부 파일을 처리할 수 없습니다.")


def install_attachments(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def store(request: Request):
        chat = getattr(request.app.state, "chat", None)
        if chat is None or not callable(getattr(chat, "create_attachment", None)):
            raise HTTPException(503)
        return chat

    @app.get("/api/v1/attachments/limits")
    async def attachment_limits(
        _owner_id: Annotated[UUID, Depends(authorize)],
    ) -> AttachmentLimitsView:
        limits = DEFAULT_LIMITS
        return AttachmentLimitsView(
            max_bytes=limits.max_bytes,
            max_per_message=limits.max_per_message,
            upload_ttl_seconds=limits.upload_ttl_seconds,
            allowed=allowed_format_views(),
        )

    @app.post("/api/v1/attachments", status_code=201)
    async def upload_attachment(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
        file: Annotated[UploadFile, File()],
        consent: Annotated[bool, Form()] = False,
        persist: Annotated[bool, Form()] = True,
    ) -> AttachmentView:
        if not consent:
            raise AttachmentError("consent_required")
        limits = DEFAULT_LIMITS
        data = await file.read(limits.max_bytes + 1)
        if len(data) > limits.max_bytes:
            raise AttachmentError("too_large", status=413)
        parsed = await parse_in_sandbox(
            data, file.filename or "", file.content_type or "", limits
        )
        chat = store(request)
        conversation = await chat.active(owner_id)
        try:
            return await chat.create_attachment(
                owner_id,
                conversation.id,
                parsed,
                data,
                consent=True,
                persistence=persist,
            )
        except ValueError as exc:
            raise AttachmentError("consent_required") from exc

    @app.get("/api/v1/attachments/{attachment_id}")
    async def attachment_detail(
        request: Request,
        attachment_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> AttachmentView:
        chat = store(request)
        return await chat.get_attachment(owner_id, attachment_id)

    @app.get("/api/v1/attachments/{attachment_id}/content")
    async def attachment_content(
        request: Request,
        attachment_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> Response:
        chat = store(request)
        data, view = await chat.attachment_content(owner_id, attachment_id)
        headers = {
            "Content-Disposition": content_disposition(view.filename or "attachment"),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        }
        return Response(content=data, media_type=view.mime, headers=headers)

    @app.delete("/api/v1/attachments/{attachment_id}")
    async def delete_attachment(
        request: Request,
        attachment_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> AttachmentView:
        chat = store(request)
        return await chat.delete_attachment(owner_id, attachment_id)

    @app.get("/api/v1/conversations/{conversation_id}/attachments")
    async def conversation_attachments(
        request: Request,
        conversation_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> AttachmentListPage:
        chat = store(request)
        items = await chat.list_attachments(owner_id, conversation_id)
        return AttachmentListPage(items=items)
