"""Chat attachment and tool error message localization (issue #232)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_attachments import ATTACHMENT_ERROR_MESSAGES
from pda_persistence.chat import AttachmentGone, ChatConflict
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_security.tools import (
    TOOL_ERROR_FALLBACK,
    TOOL_ERROR_MESSAGES,
    ToolError,
)
from test_auth import ORIGIN, Authenticator, fixture, setup

LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")


def test_attachment_error_codes_translate_all_locales() -> None:
    for code, korean in ATTACHMENT_ERROR_MESSAGES.items():
        key = f"attachment.{code}"
        assert translate_server_message(key, "ko") == korean
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean


def test_tool_error_codes_translate_all_locales() -> None:
    for code, korean in TOOL_ERROR_MESSAGES.items():
        key = f"tool.{code}"
        assert translate_server_message(key, "ko") == korean
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean

    for locale in LOCALES:
        assert "tool.fallback" in SERVER_MESSAGES[locale]
        fallback = translate_server_message("tool.fallback", locale)
        assert fallback != "tool.fallback"
        assert fallback.strip()
    assert translate_server_message("tool.fallback", "ko") == TOOL_ERROR_FALLBACK
    assert "tool_audit_unavailable" not in TOOL_ERROR_MESSAGES


def test_chat_conflict_messages_translate_all_locales() -> None:
    assert SERVER_MESSAGES["ko"]["chat.conflict_state"] == (
        "대화 상태가 변경되어 처리할 수 없습니다."
    )
    assert SERVER_MESSAGES["ko"]["chat.idempotency_conflict"] == (
        "이미 사용된 요청 ID입니다."
    )
    for key in ("chat.conflict_state", "chat.idempotency_conflict"):
        korean = SERVER_MESSAGES["ko"][key]
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean


class _ConflictChat:
    def __init__(self, code: str) -> None:
        self.code = code

    async def create_attachment(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("unexpected create_attachment call")

    async def attachment_content(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AttachmentGone

    async def submit(self, *_args: Any, **_kwargs: Any) -> Any:
        raise ChatConflict(self.code)


def test_attachment_api_error_messages_follow_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = _ConflictChat("attachment_limit")
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value

            missing_consent = client.post(
                "/api/v1/attachments",
                headers={"Origin": ORIGIN},
                files={"file": ("notes.txt", b"hello", "text/plain")},
            )
            assert missing_consent.status_code == 422
            assert missing_consent.json()["code"] == "consent_required"
            assert missing_consent.json()["message"] == translate_server_message(
                "attachment.consent_required", locale
            )

            conflict = client.post(
                "/api/v1/turns",
                headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
                json={"text": "hello", "speech": False},
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "attachment_limit"
            assert conflict.json()["message"] == translate_server_message(
                "attachment.attachment_limit", locale
            )

            gone = client.get(f"/api/v1/attachments/{uuid4()}/content")
            assert gone.status_code == 410
            assert gone.json()["code"] == "attachment_unavailable"
            assert gone.json()["message"] == translate_server_message(
                "attachment.attachment_unavailable", locale
            )


def test_chat_conflict_messages_follow_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    cases = (
        ("idempotency_conflict", "idempotency_conflict", "chat.idempotency_conflict"),
        ("conversation_busy", "conversation_busy", "chat.conflict_state"),
        ("", "idempotency_conflict", "chat.idempotency_conflict"),
    )
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            for raw_code, code, key in cases:
                app.state.chat = _ConflictChat(raw_code)
                response = client.post(
                    "/api/v1/turns",
                    headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
                    json={"text": "hello", "speech": False},
                )
                assert response.status_code == 409
                assert response.json()["code"] == code
                expected = translate_server_message(key, locale)
                assert response.json()["message"] == expected
                if code == "idempotency_conflict":
                    assert response.json()["message"] != translate_server_message(
                        "tool.idempotency_conflict", locale
                    )


def test_tool_api_error_messages_follow_server_locale() -> None:
    app, _, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.post(
                "/api/v1/tools/calls",
                json={
                    "tool_id": "unregistered",
                    "arguments": {"resource_id": "doc-1"},
                },
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
                    "Idempotency-Key": str(uuid4()),
                },
            )
            assert response.status_code == 404
            assert response.json()["code"] == "unknown_tool"
            assert response.json()["message"] == translate_server_message(
                "tool.unknown_tool", locale
            )


def test_tool_api_unknown_error_code_uses_localized_fallback() -> None:
    app, _, token = fixture()

    @app.get("/api/v1/test/tool-audit-unavailable")
    async def _raise_tool_audit_unavailable() -> None:
        raise ToolError("tool_audit_unavailable", 503)

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.get("/api/v1/test/tool-audit-unavailable")
            assert response.status_code == 503
            assert response.json()["code"] == "tool_audit_unavailable"
            expected = translate_server_message("tool.fallback", locale)
            assert response.json()["message"] == expected
            assert response.json()["message"] != translate_server_message(
                "tool.unknown_tool", locale
            )
