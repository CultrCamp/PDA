"""Provider API and Provider service message localization (issue #237)."""

from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI

from pda_api.decision_runtime import DecisionProviderRuntime
from pda_api.main import create_app
from pda_api.provider_service import (
    ProviderAPISettings,
    ProviderService,
    ProviderValidationError,
)
from pda_api.providers import install_providers
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.providers import InMemoryProviderStore, UsagePolicyConfig
from pda_persistence.settings import ChatCipher
from pda_security.safe_destination import SafeDestinationValidator

ORIGIN = "https://companion.example.test"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")
HEADERS = {"x-test-auth": "owner", "origin": ORIGIN}

PROVIDER_MESSAGES: dict[str, str] = {
    "providers.not_found": "등록된 Provider를 찾을 수 없습니다.",
    "providers.duplicate_key_scope": (
        "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다."
    ),
    "providers.duplicate_key": "이미 등록된 Provider 식별자입니다.",
    "providers.provider_disabled": (
        "비활성화된 Provider는 테스트할 수 없습니다. "
        "Provider를 활성화한 뒤 다시 테스트해 주세요."
    ),
    "providers.storage_unavailable": "Provider 저장소에 연결할 수 없습니다.",
    "providers.endpoint_unresolved": (
        "Provider 호스트를 찾을 수 없습니다. 엔드포인트 주소를 확인해 주세요."
    ),
    "providers.endpoint_blocked": (
        "보안 정책상 허용되지 않는 엔드포인트 주소입니다."
    ),
    "providers.slot_release_rejected": (
        "슬롯이 활성 프로세스에 의해 점유 중이거나 "
        "요청 ID·epoch가 일치하지 않습니다."
    ),
    "providers.install_apply_failed": "설치용 Provider 설정을 적용할 수 없습니다.",
    "providers.decision_options_only_for_decision": (
        "decision_options는 Decision Provider에만 설정할 수 있습니다."
    ),
    "providers.systemone_evaluate_only": (
        "SystemOne Decision Provider는 evaluate 모드만 지원합니다."
    ),
    "providers.mtls_file_missing": (
        "mTLS {label} 파일을 찾을 수 없습니다: {path}"
    ),
    "providers.decision_capability_only": (
        "Decision Provider는 decision 기능만 사용할 수 있습니다."
    ),
    "providers.decision_capability_requires_decision_adapter": (
        "decision 기능은 Decision Provider 타입에서만 사용할 수 있습니다."
    ),
    "providers.unsupported_capability": (
        "{adapter_type} Provider는 {capabilities} 기능을 지원하지 않습니다."
    ),
}


def test_provider_messages_translate_all_locales() -> None:
    for key, korean in PROVIDER_MESSAGES.items():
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


def _validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        if host == "unresolved.example.test":
            raise OSError("host could not be resolved")
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _make_app(
    tmp_path: Path,
    *,
    owner_id: UUID,
) -> tuple[FastAPI, InMemoryProviderStore]:
    async def authorize(request) -> UUID:
        if request.headers.get("x-test-auth") != "owner":
            from starlette.exceptions import HTTPException

            raise HTTPException(401)
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    slot_root = tmp_path / "slots"
    slot_root.mkdir(exist_ok=True)
    install_providers(
        app,
        authorize=authorize,
        origin=ORIGIN,
        store=store,
        settings=ProviderAPISettings(slot_root=slot_root),
    )
    app.state.decision_runtime = DecisionProviderRuntime(validator=_validator())
    return app, store


def _assert_error(
    response: httpx2.Response,
    *,
    status: int,
    code: str,
    key: str,
    locale: str,
    **params: object,
) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code
    assert body["message"] == translate_server_message(key, locale, **params)


def test_provider_api_errors_follow_server_locale(tmp_path: Path) -> None:
    async def run() -> None:
        for locale in LOCALES:
            owner = uuid4()
            app, _store = _make_app(tmp_path, owner_id=owner)
            app.state.current_locale = lambda value=locale: value
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                missing = await client.post(
                    f"/api/v1/providers/{uuid4()}/test", headers=HEADERS
                )
                _assert_error(
                    missing,
                    status=404,
                    code="provider_not_found",
                    key="providers.not_found",
                    locale=locale,
                )

                disabled = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "disabled",
                        "endpoint": "https://disabled.example.test/v1",
                        "enabled": False,
                    },
                )
                assert disabled.status_code == 201, disabled.text
                disabled_test = await client.post(
                    f"/api/v1/providers/{disabled.json()['id']}/test",
                    headers=HEADERS,
                )
                _assert_error(
                    disabled_test,
                    status=409,
                    code="provider_disabled",
                    key="providers.provider_disabled",
                    locale=locale,
                )

                created = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "duplicate",
                        "endpoint": "https://duplicate.example.test/v1",
                    },
                )
                assert created.status_code == 201, created.text
                duplicate = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "duplicate",
                        "endpoint": "https://duplicate.example.test/v1",
                    },
                )
                _assert_error(
                    duplicate,
                    status=409,
                    code="duplicate_provider_key",
                    key="providers.duplicate_key",
                    locale=locale,
                )

                scoped = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "scope-a",
                        "endpoint": "https://scope.example.test/v1",
                        "api_key": "sk-scope-secret",
                    },
                )
                assert scoped.status_code == 201, scoped.text
                duplicate_scope = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "scope-b",
                        "endpoint": "https://scope.example.test/v1",
                        "api_key": "sk-scope-secret",
                    },
                )
                _assert_error(
                    duplicate_scope,
                    status=409,
                    code="duplicate_key_scope",
                    key="providers.duplicate_key_scope",
                    locale=locale,
                )

                blocked = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "blocked",
                        "endpoint": "ftp://blocked.example.test/v1",
                    },
                )
                _assert_error(
                    blocked,
                    status=422,
                    code="endpoint_blocked",
                    key="providers.endpoint_blocked",
                    locale=locale,
                )

                unresolved = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "unresolved",
                        "adapter_type": "rest_decisions_v1",
                        "endpoint": "https://unresolved.example.test",
                        "capabilities": ["decision"],
                    },
                )
                _assert_error(
                    unresolved,
                    status=422,
                    code="endpoint_unresolved",
                    key="providers.endpoint_unresolved",
                    locale=locale,
                )

                unsupported = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "unsupported",
                        "adapter_type": "typecast",
                        "endpoint": "https://api.typecast.ai",
                        "capabilities": ["llm"],
                        "capability_models": {"llm": "ssfm-v31"},
                    },
                )
                _assert_error(
                    unsupported,
                    status=422,
                    code="unsupported_capability",
                    key="providers.unsupported_capability",
                    locale=locale,
                    adapter_type="typecast",
                    capabilities="llm",
                )

                systemone = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "systemone-mode",
                        "adapter_type": "typesafe_systemone_v1",
                        "endpoint": "https://decisions.example.test",
                        "decision_options": {"evaluate_mode": "record"},
                    },
                )
                _assert_error(
                    systemone,
                    status=422,
                    code="invalid_request",
                    key="providers.systemone_evaluate_only",
                    locale=locale,
                )

                missing_cert = tmp_path / "missing-client.pem"
                mtls = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "mtls-missing",
                        "adapter_type": "rest_decisions_v1",
                        "endpoint": "https://decisions.example.test",
                        "decision_options": {
                            "auth_type": "mtls",
                            "client_cert_path": str(missing_cert),
                            "client_key_path": str(missing_cert),
                        },
                    },
                )
                _assert_error(
                    mtls,
                    status=422,
                    code="invalid_request",
                    key="providers.mtls_file_missing",
                    locale=locale,
                    label="client_cert_path",
                    path=str(missing_cert),
                )

                decision_options = await client.patch(
                    f"/api/v1/providers/{created.json()['id']}",
                    headers=HEADERS,
                    json={"decision_options": {"path": "/v1/decisions"}},
                )
                _assert_error(
                    decision_options,
                    status=422,
                    code="invalid_request",
                    key="providers.decision_options_only_for_decision",
                    locale=locale,
                )

                plain = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "plain",
                        "endpoint": "https://plain.example.test/v1",
                    },
                )
                assert plain.status_code == 201, plain.text
                decision_cap = await client.patch(
                    f"/api/v1/providers/{plain.json()['id']}",
                    headers=HEADERS,
                    json={"capabilities": ["decision"]},
                )
                _assert_error(
                    decision_cap,
                    status=422,
                    code="unsupported_capability",
                    key="providers.decision_capability_requires_decision_adapter",
                    locale=locale,
                )

                decision = await client.post(
                    "/api/v1/providers",
                    headers=HEADERS,
                    json={
                        "provider_key": "decision-valid",
                        "adapter_type": "rest_decisions_v1",
                        "endpoint": "https://decisions.example.test",
                        "capabilities": ["decision"],
                    },
                )
                assert decision.status_code == 201, decision.text
                decision_only = await client.patch(
                    f"/api/v1/providers/{decision.json()['id']}",
                    headers=HEADERS,
                    json={"capabilities": ["llm"]},
                )
                _assert_error(
                    decision_only,
                    status=422,
                    code="unsupported_capability",
                    key="providers.decision_capability_only",
                    locale=locale,
                )

                slot_release = await client.post(
                    f"/api/v1/providers/{plain.json()['id']}/slot/release",
                    headers=HEADERS,
                    json={
                        "request_id": str(uuid4()),
                        "expected_epoch": 1,
                        "reason": "operator recovery",
                    },
                )
                _assert_error(
                    slot_release,
                    status=409,
                    code="slot_release_rejected",
                    key="providers.slot_release_rejected",
                    locale=locale,
                )

                app.state.providers_store = None
                unavailable = await client.get("/api/v1/providers", headers=HEADERS)
                _assert_error(
                    unavailable,
                    status=503,
                    code="provider_store_unavailable",
                    key="providers.storage_unavailable",
                    locale=locale,
                )

    asyncio.run(run())


def test_provider_service_default_locale_keeps_korean_messages() -> None:
    async def run() -> None:
        store = InMemoryProviderStore(
            ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
        )
        service = ProviderService(store, settings=ProviderAPISettings())
        with pytest.raises(ProviderValidationError) as exc_info:
            await service.create_provider(
                uuid4(),
                provider_key="typecast-llm",
                adapter_type="typecast",
                endpoint="https://api.typecast.ai",
                capabilities=["llm"],
                capability_models={"llm": "ssfm-v31"},
                api_key=None,
                timeout_seconds=60.0,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
                trace_id=uuid4(),
            )
        assert exc_info.value.code == "unsupported_capability"
        assert str(exc_info.value) == (
            "typecast Provider는 llm 기능을 지원하지 않습니다."
        )

    asyncio.run(run())
