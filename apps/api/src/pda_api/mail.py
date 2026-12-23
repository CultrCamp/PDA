"""Mail account, recipient allowlist, and usage policy API (ADR-021, FR-11/16/18)."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from pda_mail.model import (
    MailAccess,
    MailAccountCreate,
    MailAccountMode,
    MailAccountUpdate,
    MailConflict,
    MailMissing,
    MailUnavailable,
)
from pda_mail.policy import MailPolicyDenied
from pda_mail.service import MailAccountService
from pda_persistence.mail_memory import InMemoryMailStore

logger = logging.getLogger(__name__)

_POLICY_STATUS = {
    "mail_policy_read_not_allowed": "이 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다.",
    "mail_policy_write_not_allowed": "이 계정은 쓰기가 꺼져 있어 발송할 수 없습니다.",
    "mail_policy_operation_not_allowed": "사이드채널 알림 경로는 발송만 허용합니다.",
    "mail_account_mode_not_supported": "계정 모드에서 지원하지 않는 작업입니다.",
    "mail_account_disabled": "비활성화된 메일 계정입니다.",
    "mail_recipient_not_allowed": "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다.",
    "mail_allowlist_empty": "수신자 화이트리스트가 비어 있어 발송할 수 없습니다.",
}


MailAccountCreateRequest = MailAccountCreate
MailAccountUpdateRequest = MailAccountUpdate


class MailAccountView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    label: str
    mode: MailAccountMode
    enabled: bool
    access: MailAccess
    smtp_host: str | None
    smtp_port: int | None
    smtp_tls: bool
    smtp_username_set: bool
    smtp_password_set: bool
    imap_host: str | None
    imap_port: int | None
    imap_tls: bool
    imap_username_set: bool
    imap_password_set: bool
    created_at: datetime
    updated_at: datetime


class MailAccountList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[MailAccountView]


class AllowlistView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    addresses: list[str]


class AllowlistAddRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address: str = Field(min_length=3, max_length=254)


def _view(account) -> MailAccountView:
    return MailAccountView(
        id=account.id,
        label=account.label,
        mode=account.mode,
        enabled=account.enabled,
        access=account.access,
        smtp_host=account.smtp_host,
        smtp_port=account.smtp_port,
        smtp_tls=account.smtp_tls,
        smtp_username_set=account.smtp_username_set,
        smtp_password_set=account.smtp_password_set,
        imap_host=account.imap_host,
        imap_port=account.imap_port,
        imap_tls=account.imap_tls,
        imap_username_set=account.imap_username_set,
        imap_password_set=account.imap_password_set,
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


def install_mail(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> MailAccountService:
    if getattr(app.state, "mail", None) is None:
        app.state.mail = InMemoryMailStore()

    def service(request: Request) -> MailAccountService:
        store = getattr(request.app.state, "mail", None)
        if store is None:
            store = InMemoryMailStore()
            request.app.state.mail = store
        return MailAccountService(store)

    def error_response(request: Request, status: int, code: str, message: str):
        from pda_api.main import Error

        trace_id = getattr(request.state, "trace_id", None)
        if trace_id is None:
            from uuid import uuid4

            trace_id = uuid4()
        body = Error(code=code, message=message, trace_id=trace_id)
        return JSONResponse(body.model_dump(mode="json"), status_code=status)

    @app.exception_handler(MailMissing)
    async def mail_missing(request: Request, _exc: MailMissing):
        return error_response(
            request, 404, "not_found", "요청한 메일 계정을 찾을 수 없습니다."
        )

    @app.exception_handler(MailConflict)
    async def mail_conflict(request: Request, exc: MailConflict):
        return error_response(
            request, 409, exc.code, "같은 이름의 메일 계정이 이미 있습니다."
        )

    @app.exception_handler(MailUnavailable)
    async def mail_unavailable(request: Request, exc: MailUnavailable):
        logger.error(
            "mail_storage_unavailable trace_id=%s",
            getattr(request.state, "trace_id", None),
            exc_info=exc,
        )
        return error_response(
            request, 503, "storage_unavailable", "메일 저장소에 연결할 수 없습니다."
        )

    @app.exception_handler(MailPolicyDenied)
    async def mail_policy_denied(request: Request, exc: MailPolicyDenied):
        return error_response(
            request,
            403,
            exc.code,
            _POLICY_STATUS.get(exc.code, "메일 정책상 허용되지 않은 작업입니다."),
        )

    Owner = Annotated[UUID, Depends(authorize)]

    @app.get("/api/v1/mail/accounts")
    async def list_mail_accounts(request: Request, owner_id: Owner) -> MailAccountList:
        items = await service(request).list_accounts(owner_id)
        return MailAccountList(items=[_view(item) for item in items])

    @app.post("/api/v1/mail/accounts", status_code=201)
    async def create_mail_account(
        request: Request, body: MailAccountCreateRequest, owner_id: Owner
    ) -> MailAccountView:
        account = await service(request).create_account(owner_id, body)
        return _view(account)

    @app.get("/api/v1/mail/accounts/{account_id}")
    async def get_mail_account(
        request: Request, account_id: UUID, owner_id: Owner
    ) -> MailAccountView:
        return _view(await service(request).get_account(owner_id, account_id))

    @app.patch("/api/v1/mail/accounts/{account_id}")
    async def update_mail_account(
        request: Request,
        account_id: UUID,
        body: MailAccountUpdateRequest,
        owner_id: Owner,
    ) -> MailAccountView:
        try:
            account = await service(request).update_account(owner_id, account_id, body)
        except ValueError:
            raise HTTPException(422) from None
        return _view(account)

    @app.delete("/api/v1/mail/accounts/{account_id}")
    async def delete_mail_account(
        request: Request, account_id: UUID, owner_id: Owner
    ) -> dict[str, bool]:
        await service(request).delete_account(owner_id, account_id)
        return {"deleted": True}

    @app.get("/api/v1/mail/allowlist")
    async def get_mail_allowlist(request: Request, owner_id: Owner) -> AllowlistView:
        return AllowlistView(addresses=await service(request).list_allowlist(owner_id))

    @app.post("/api/v1/mail/allowlist", status_code=201)
    async def add_mail_allowlist(
        request: Request, body: AllowlistAddRequest, owner_id: Owner
    ) -> AllowlistView:
        try:
            addresses = await service(request).add_allowlist(owner_id, body.address)
        except ValueError:
            raise HTTPException(422) from None
        return AllowlistView(addresses=addresses)

    @app.delete("/api/v1/mail/allowlist/{address}")
    async def remove_mail_allowlist(
        request: Request, address: str, owner_id: Owner
    ) -> AllowlistView:
        try:
            addresses = await service(request).remove_allowlist(owner_id, address)
        except ValueError:
            raise HTTPException(422) from None
        return AllowlistView(addresses=addresses)

    return app.state.mail


__all__ = [
    "AllowlistAddRequest",
    "AllowlistView",
    "MailAccountCreateRequest",
    "MailAccountList",
    "MailAccountUpdateRequest",
    "MailAccountView",
    "install_mail",
]
