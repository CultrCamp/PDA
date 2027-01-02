"""Mail account, recipient allowlist, and usage policy API (ADR-021, FR-11/16/18)."""

import logging
import traceback
from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mail.model import (
    MailAccountCreate,
    MailAccountUpdate,
    MailAccountView,
    MailConflict,
    MailMissing,
    MailUnavailable,
)
from pda_mail.policy import MailPolicyDenied
from pda_mail.service import MailAccountService
from pda_persistence.i18n import translate_server_message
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
    return MailAccountView.from_account(account)


def install_mail(app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]) -> None:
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
            request,
            404,
            "not_found",
            translate_server_message(
                "mail.not_found", current_locale(request.app)
            ),
        )

    @app.exception_handler(MailConflict)
    async def mail_conflict(request: Request, exc: MailConflict):
        return error_response(
            request,
            409,
            exc.code,
            translate_server_message(
                "mail.conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(MailUnavailable)
    async def mail_unavailable(request: Request, exc: MailUnavailable):
        exception_class, reason = classify_exception(exc)
        logger.error(
            "mail_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            getattr(request.state, "trace_id", None),
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error_response(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "mail.storage_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(MailPolicyDenied)
    async def mail_policy_denied(request: Request, exc: MailPolicyDenied):
        locale = current_locale(request.app)
        key = f"mail.{exc.code}"
        message = translate_server_message(key, locale)
        if message == key:
            message = translate_server_message("mail.policy_fallback", locale)
            if message == "mail.policy_fallback":
                message = _POLICY_STATUS.get(
                    exc.code, "메일 정책상 허용되지 않은 작업입니다."
                )
        return error_response(request, 403, exc.code, message)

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

    @app.delete("/api/v1/mail/allowlist")
    async def remove_mail_allowlist(
        request: Request, address: str, owner_id: Owner
    ) -> AllowlistView:
        try:
            addresses = await service(request).remove_allowlist(owner_id, address)
        except ValueError:
            raise HTTPException(422) from None
        return AllowlistView(addresses=addresses)


__all__ = [
    "AllowlistAddRequest",
    "AllowlistView",
    "MailAccountCreateRequest",
    "MailAccountList",
    "MailAccountUpdateRequest",
    "MailAccountView",
    "install_mail",
]
