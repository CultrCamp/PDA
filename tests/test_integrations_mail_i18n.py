"""Integration (MCP) and mail API message localization (issue #238)."""

from __future__ import annotations

from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pda_api.integrations import install_integrations
from pda_api.main import create_app
from pda_mail.model import MailAccount, MailUnavailable
from pda_mail.policy import MailPolicyCode, MailPolicyDenied
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationTransportDenied,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.integrations import IntegrationUnavailable
from pda_persistence.mail_memory import InMemoryMailStore

ORIGIN = "http://testserver"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")

INTEGRATION_STATUS: dict[str, int] = {
    "integration_missing": 404,
    "integration_label_conflict": 409,
    "command_not_allowed": 422,
    "cwd_not_allowed": 422,
    "endpoint_not_allowed": 422,
    "auth_not_allowed": 422,
    "secret_required": 422,
    "auth_header_required": 422,
    "auth_query_param_required": 422,
    "oauth2_token_url_required": 422,
    "oauth2_token_url_invalid": 422,
    "oauth2_client_id_required": 422,
    "oauth2_authorization_url_required": 422,
    "oauth2_authorization_url_invalid": 422,
    "oauth_discovery_failed": 503,
    "oauth_registration_failed": 503,
    "oauth_not_configured": 422,
    "oauth_state_invalid": 400,
    "oauth_exchange_failed": 503,
    "oauth_not_authorized": 409,
    "oauth_token_refresh_failed": 503,
    "secret_missing": 409,
    "integration_disabled": 409,
    "discovery_failed": 503,
    "template_invalid": 422,
    "template_too_large": 422,
    "template_required": 422,
    "guideline_required": 422,
    "guideline_too_large": 422,
    "params_schema_invalid": 422,
    "params_schema_too_large": 422,
    "request_timed_out_cf": 524,
    "request_timed_out_server": 504,
    "request_timed_out": 408,
}

INTEGRATION_MESSAGES: dict[str, str] = {
    "integrations.integration_missing": "요청한 MCP 통합을 찾을 수 없습니다.",
    "integrations.integration_label_conflict": (
        "같은 이름의 MCP 통합이 이미 있습니다."
    ),
    "integrations.command_not_allowed": "허용되지 않은 STDIO 실행 명령입니다.",
    "integrations.cwd_not_allowed": "허용되지 않은 STDIO 작업 디렉터리입니다.",
    "integrations.endpoint_not_allowed": "MCP endpoint는 HTTPS 주소여야 합니다.",
    "integrations.auth_not_allowed": (
        "MCP HTTP 통합에만 인증을 설정할 수 있습니다."
    ),
    "integrations.secret_required": "인증 방식에 필요한 비밀값을 입력해 주세요.",
    "integrations.auth_header_required": "인증 헤더 이름을 확인해 주세요.",
    "integrations.auth_query_param_required": (
        "인증 쿼리 파라미터 이름을 확인해 주세요."
    ),
    "integrations.oauth2_token_url_required": (
        "OAuth2 토큰 URL을 입력해 주세요."
    ),
    "integrations.oauth2_token_url_invalid": (
        "OAuth2 토큰 URL은 HTTPS여야 합니다."
    ),
    "integrations.oauth2_client_id_required": (
        "OAuth2 Client ID를 입력해 주세요."
    ),
    "integrations.oauth2_authorization_url_required": (
        "OAuth2 인증 URL을 입력해 주세요."
    ),
    "integrations.oauth2_authorization_url_invalid": (
        "OAuth2 인증 URL은 HTTPS여야 합니다."
    ),
    "integrations.oauth_discovery_failed": (
        "MCP 서버의 OAuth 설정을 자동으로 찾지 못했습니다."
    ),
    "integrations.oauth_registration_failed": (
        "OAuth 클라이언트를 자동으로 등록하지 못했습니다."
    ),
    "integrations.oauth_not_configured": (
        "OAuth2 Authorization Code 설정이 완료되지 않았습니다."
    ),
    "integrations.oauth_state_invalid": (
        "OAuth2 인증 상태가 유효하지 않거나 만료되었습니다."
    ),
    "integrations.oauth_exchange_failed": "OAuth2 토큰 교환에 실패했습니다.",
    "integrations.oauth_not_authorized": (
        "OAuth2 인증이 필요합니다. 연동 화면에서 인증을 시작해 주세요."
    ),
    "integrations.oauth_token_refresh_failed": (
        "OAuth2 토큰을 갱신하지 못했습니다. 다시 인증해 주세요."
    ),
    "integrations.secret_missing": (
        "MCP 인증 비밀이 저장되지 않았습니다. 비밀값을 다시 입력해 주세요."
    ),
    "integrations.integration_disabled": "비활성화된 MCP 통합입니다.",
    "integrations.discovery_failed": (
        "MCP 서버에서 도구 목록을 가져오지 못했습니다."
    ),
    "integrations.template_invalid": "위젯 템플릿 형식이 올바르지 않습니다.",
    "integrations.template_too_large": (
        "위젯 템플릿이 허용 크기를 초과했습니다."
    ),
    "integrations.template_required": "위젯 템플릿이 필요합니다.",
    "integrations.guideline_required": "위젯 가이드라인이 필요합니다.",
    "integrations.guideline_too_large": (
        "위젯 가이드라인이 허용 크기를 초과했습니다."
    ),
    "integrations.params_schema_invalid": (
        "위젯 파라미터 스키마가 올바르지 않습니다."
    ),
    "integrations.params_schema_too_large": (
        "위젯 파라미터 스키마가 허용 크기를 초과했습니다."
    ),
    "integrations.request_timed_out_cf": (
        "요청 대기 시간이 초과되었습니다. "
        "백그라운드에서 계속 처리 중일 수 있습니다."
    ),
    "integrations.request_timed_out_server": (
        "서버에서 요청 대기 시간이 초과되었습니다."
    ),
    "integrations.request_timed_out": (
        "브라우저에서 요청 대기 시간이 초과되었습니다."
    ),
    "integrations.integration_storage_unavailable": (
        "MCP 통합 저장소에 연결할 수 없습니다."
    ),
    "integrations.fallback": "MCP 통합 요청을 처리할 수 없습니다.",
}

MAIL_POLICY_CODES = (
    "mail_policy_read_not_allowed",
    "mail_policy_write_not_allowed",
    "mail_policy_operation_not_allowed",
    "mail_account_mode_not_supported",
    "mail_account_disabled",
    "mail_recipient_not_allowed",
    "mail_allowlist_empty",
)

MAIL_MESSAGES: dict[str, str] = {
    "mail.mail_policy_read_not_allowed": (
        "이 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다."
    ),
    "mail.mail_policy_write_not_allowed": (
        "이 계정은 쓰기가 꺼져 있어 발송할 수 없습니다."
    ),
    "mail.mail_policy_operation_not_allowed": (
        "사이드채널 알림 경로는 발송만 허용합니다."
    ),
    "mail.mail_account_mode_not_supported": (
        "계정 모드에서 지원하지 않는 작업입니다."
    ),
    "mail.mail_account_disabled": "비활성화된 메일 계정입니다.",
    "mail.mail_recipient_not_allowed": (
        "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다."
    ),
    "mail.mail_allowlist_empty": (
        "수신자 화이트리스트가 비어 있어 발송할 수 없습니다."
    ),
    "mail.not_found": "요청한 메일 계정을 찾을 수 없습니다.",
    "mail.conflict": "같은 이름의 메일 계정이 이미 있습니다.",
    "mail.storage_unavailable": "메일 저장소에 연결할 수 없습니다.",
    "mail.policy_fallback": "메일 정책상 허용되지 않은 작업입니다.",
}


def test_integration_and_mail_messages_translate_all_locales() -> None:
    for key, korean in {**INTEGRATION_MESSAGES, **MAIL_MESSAGES}.items():
        assert SERVER_MESSAGES["ko"][key] == korean
        assert translate_server_message(key) == korean
        assert translate_server_message(key, "ko") == korean
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean


def test_integration_mail_keys_match_across_locales() -> None:
    expected = {
        key
        for key in SERVER_MESSAGES["ko"]
        if key.startswith(("integrations.", "mail."))
    }
    for locale in LOCALES:
        actual = {
            key
            for key in SERVER_MESSAGES[locale]
            if key.startswith(("integrations.", "mail."))
        }
        assert actual == expected


class _RaisingIntegrationManager(MCPManager):
    def __init__(self) -> None:
        super().__init__(InMemoryIntegrationStore())
        self.error: Exception | None = None

    async def get(self, owner_id: UUID, integration_id: UUID) -> Integration:
        if self.error is not None:
            raise self.error
        return await super().get(owner_id, integration_id)


def _integration_app() -> tuple[FastAPI, UUID, _RaisingIntegrationManager]:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    manager = _RaisingIntegrationManager()
    install_integrations(app, authorize, manager=manager)
    return app, owner_id, manager


def test_integration_api_errors_follow_server_locale() -> None:
    headers = {"Origin": ORIGIN}
    for locale in LOCALES:
        app, _owner_id, manager = _integration_app()
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            missing = client.get(f"/api/v1/integrations/{uuid4()}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "integration_missing"
            assert missing.json()["message"] == translate_server_message(
                "integrations.integration_missing", locale
            )

            duplicate_body = {
                "label": "duplicate",
                "kind": "mcp_http",
                "endpoint": "https://mcp.example.test/mcp",
                "enabled": False,
            }
            created = client.post(
                "/api/v1/integrations", json=duplicate_body, headers=headers
            )
            assert created.status_code == 201, created.text
            duplicate = client.post(
                "/api/v1/integrations", json=duplicate_body, headers=headers
            )
            assert duplicate.status_code == 409
            assert duplicate.json()["code"] == "integration_label_conflict"
            assert duplicate.json()["message"] == translate_server_message(
                "integrations.integration_label_conflict", locale
            )

            command = client.post(
                "/api/v1/integrations",
                json={
                    "label": "stdio-bad",
                    "kind": "mcp_stdio",
                    "command": "python",
                    "enabled": False,
                },
                headers=headers,
            )
            assert command.status_code == 422
            assert command.json()["code"] == "command_not_allowed"
            assert command.json()["message"] == translate_server_message(
                "integrations.command_not_allowed", locale
            )

            endpoint = client.post(
                "/api/v1/integrations",
                json={
                    "label": "http-bad",
                    "kind": "mcp_http",
                    "endpoint": "http://mcp.example.test/mcp",
                    "enabled": False,
                },
                headers=headers,
            )
            assert endpoint.status_code == 422
            assert endpoint.json()["code"] == "endpoint_not_allowed"
            assert endpoint.json()["message"] == translate_server_message(
                "integrations.endpoint_not_allowed", locale
            )

            integration_id = uuid4()
            for code, status in INTEGRATION_STATUS.items():
                manager.error = IntegrationTransportDenied(code)
                response = client.get(f"/api/v1/integrations/{integration_id}")
                assert response.status_code == status, (code, response.text)
                body = response.json()
                assert body["code"] == code
                assert body["message"] == translate_server_message(
                    f"integrations.{code}", locale
                )

            manager.error = IntegrationUnavailable()
            unavailable = client.get(f"/api/v1/integrations/{integration_id}")
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "integration_storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "integrations.integration_storage_unavailable", locale
            )

            manager.error = IntegrationTransportDenied("unexpected_code")
            fallback = client.get(f"/api/v1/integrations/{integration_id}")
            assert fallback.status_code == 400
            assert fallback.json()["code"] == "unexpected_code"
            assert fallback.json()["message"] == translate_server_message(
                "integrations.fallback", locale
            )


class _UnavailableMailStore(InMemoryMailStore):
    async def list_accounts(self, owner_id: UUID) -> list[MailAccount]:
        raise MailUnavailable


def _mail_app() -> tuple[FastAPI, UUID]:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)

    @app.get("/test/mail-policy/{code}")
    async def mail_policy_probe(code: str) -> dict[str, bool]:
        raise MailPolicyDenied(cast(MailPolicyCode, code))

    return app, owner_id


def test_mail_api_errors_follow_server_locale() -> None:
    headers = {"Origin": ORIGIN}
    for locale in LOCALES:
        app, _owner_id = _mail_app()
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            missing = client.get(f"/api/v1/mail/accounts/{uuid4()}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "not_found"
            assert missing.json()["message"] == translate_server_message(
                "mail.not_found", locale
            )

            account = {
                "label": "work",
                "mode": "smtp",
                "smtp": {
                    "host": "smtp.example.test",
                    "port": 587,
                    "tls": True,
                    "username": "sender@example.test",
                    "password": "smtp-secret",
                },
                "imap": {},
                "access": {"read": False, "write": False},
            }
            created = client.post(
                "/api/v1/mail/accounts", json=account, headers=headers
            )
            assert created.status_code == 201, created.text
            duplicate = client.post(
                "/api/v1/mail/accounts", json=account, headers=headers
            )
            assert duplicate.status_code == 409
            assert duplicate.json()["code"] == "mail_account_label_conflict"
            assert duplicate.json()["message"] == translate_server_message(
                "mail.conflict", locale
            )

            for code in MAIL_POLICY_CODES:
                denied = client.get(f"/test/mail-policy/{code}")
                assert denied.status_code == 403
                assert denied.json()["code"] == code
                assert denied.json()["message"] == translate_server_message(
                    f"mail.{code}", locale
                )

            fallback = client.get("/test/mail-policy/unknown_policy_code")
            assert fallback.status_code == 403
            assert fallback.json()["code"] == "unknown_policy_code"
            assert fallback.json()["message"] == translate_server_message(
                "mail.policy_fallback", locale
            )

            app.state.mail = _UnavailableMailStore()
            unavailable = client.get("/api/v1/mail/accounts")
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "mail.storage_unavailable", locale
            )
