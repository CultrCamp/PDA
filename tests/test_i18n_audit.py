"""Whole-catalog server i18n integrity and localized module audit (issue #239)."""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.frames import FRAME_ERROR_MESSAGES
from pda_api.main import create_app
from pda_api.server import build_server_briefing_item
from pda_persistence.audit_read import AuditReadUnavailable
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.proactive import ProactiveUnavailable
from pda_scheduler import PriorityJobScheduler

ORIGIN = "http://testserver"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")
HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
NEW_MESSAGE_PREFIXES = (
    "frames.",
    "timezone.",
    "jobs.",
    "proactive.",
    "operations.",
    "briefing.",
)
API_PACKAGE_DIR = (
    Path(__file__).resolve().parents[1] / "apps" / "api" / "src" / "pda_api"
)
# API modules that intentionally keep Korean default fallback tables. The
# Korean catalog in pda_persistence.i18n is the source of truth for server
# messages, so these files hold the original Korean defaults (asserted by
# test_frames_korean_defaults_are_preserved and the locale tests below).
# Every other module under pda_api must localize through
# pda_persistence.i18n instead of hardcoding Korean string literals.
KOREAN_DEFAULT_FALLBACK_FILES = {
    "auth.py": "AUTH_ERROR_MESSAGES default table",
    "setup.py": "_FIELD_MESSAGES and InstallConfigError fallback messages",
    "integrations.py": "_STATUS and integration error fallback messages",
    "mail.py": "_POLICY_STATUS and mail policy fallback messages",
    "frames.py": "FRAME_ERROR_MESSAGES and frame error fallback messages",
    "server_timezone.py": (
        "_INVALID_TIMEZONE_MESSAGE, _STORAGE_UNAVAILABLE_MESSAGE, "
        "_INSTALL_CONFIG_ERRORS and fallback messages"
    ),
    "attachments.py": "attachment error fallback message",
}
_TRIVIA_TOKENS = frozenset({tokenize.COMMENT, tokenize.NL})
_STATEMENT_START_TOKENS = frozenset(
    {tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT}
)


def _authorized_app():
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    return create_app(authorize=authorize, origin=ORIGIN)


def test_server_messages_catalog_integrity() -> None:
    assert set(SERVER_MESSAGES) == set(LOCALES)
    base = SERVER_MESSAGES["ko"]
    base_keys = set(base)
    base_placeholders = {
        key: set(PLACEHOLDER.findall(value)) for key, value in base.items()
    }

    for prefix in NEW_MESSAGE_PREFIXES:
        assert any(key.startswith(prefix) for key in base_keys), prefix

    for locale, catalog in SERVER_MESSAGES.items():
        assert set(catalog) == base_keys, locale
        for key, value in catalog.items():
            assert isinstance(value, str), (locale, key)
            assert value.strip() == value and value, (locale, key)
            assert set(PLACEHOLDER.findall(value)) == base_placeholders[key], (
                locale,
                key,
            )
            if locale != "ko":
                assert HANGUL.search(value) is None, (locale, key, value)


def test_frames_korean_defaults_are_preserved() -> None:
    for code, korean in FRAME_ERROR_MESSAGES.items():
        assert SERVER_MESSAGES["ko"][f"frames.{code}"] == korean


def test_frames_error_messages_follow_server_locale() -> None:
    app = _authorized_app()
    with TestClient(app, base_url=ORIGIN) as client:
        default = client.post(
            "/api/v1/vision/frames",
            content=b"{",
            headers={"Origin": ORIGIN},
        )
        assert default.status_code == 422
        assert default.json()["code"] == "invalid_request"
        assert (
            default.json()["message"]
            == SERVER_MESSAGES["ko"]["frames.invalid_request"]
        )

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.post(
                "/api/v1/vision/frames",
                content=b"{",
                headers={"Origin": ORIGIN},
            )
            assert response.status_code == 422
            assert response.json()["code"] == "invalid_request"
            assert response.json()["message"] == translate_server_message(
                "frames.invalid_request", locale
            )


def test_server_timezone_error_messages_follow_server_locale() -> None:
    app = _authorized_app()
    with TestClient(app, base_url=ORIGIN) as client:
        default = client.get("/api/v1/settings/timezone")
        assert default.status_code == 503
        assert default.json()["code"] == "storage_unavailable"
        assert (
            default.json()["message"]
            == SERVER_MESSAGES["ko"]["timezone.storage_unavailable"]
        )

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.get("/api/v1/settings/timezone")
            assert response.status_code == 503
            assert response.json()["message"] == translate_server_message(
                "timezone.storage_unavailable", locale
            )

            invalid = client.put(
                "/api/v1/settings/timezone",
                headers={"Origin": ORIGIN},
                json={"timezone": 123, "expected_version": 0},
            )
            assert invalid.status_code == 422
            body = invalid.json()
            expected = translate_server_message("timezone.invalid_timezone", locale)
            assert body["code"] == "invalid_timezone"
            assert body["message"] == expected
            assert body["fields"] == [
                {
                    "field": "timezone",
                    "code": "invalid_timezone",
                    "message": expected,
                }
            ]


def test_jobs_error_messages_follow_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.job_scheduler = PriorityJobScheduler()
    app.state.job_owner_id = owner_id
    missing_job = str(uuid4())
    with TestClient(app, base_url=ORIGIN) as client:
        default = client.get(f"/api/v1/jobs/{missing_job}")
        assert default.status_code == 404
        assert default.json()["code"] == "not_found"
        assert (
            default.json()["message"]
            == SERVER_MESSAGES["ko"]["jobs.not_found"]
        )

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.get(f"/api/v1/jobs/{missing_job}")
            assert response.status_code == 404
            assert response.json()["code"] == "not_found"
            assert response.json()["message"] == translate_server_message(
                "jobs.not_found", locale
            )


class _UnavailableProactiveStore:
    async def get(self, owner_id: UUID):
        del owner_id
        raise ProactiveUnavailable("unavailable")


def test_proactive_error_messages_follow_server_locale() -> None:
    app = _authorized_app()
    with TestClient(app, base_url=ORIGIN) as client:
        default = client.post(
            "/api/v1/proactive/stop",
            headers={"Origin": ORIGIN},
            json={"expected_version": 99},
        )
        assert default.status_code == 409
        assert default.json()["code"] == "proactive_policy_conflict"
        assert (
            default.json()["message"]
            == SERVER_MESSAGES["ko"]["proactive.policy_conflict"]
        )

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            conflict = client.post(
                "/api/v1/proactive/stop",
                headers={"Origin": ORIGIN},
                json={"expected_version": 99},
            )
            assert conflict.status_code == 409
            assert conflict.json()["message"] == translate_server_message(
                "proactive.policy_conflict", locale
            )

        app.state.proactive_policy_store = _UnavailableProactiveStore()
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            unavailable = client.get("/api/v1/settings/proactive")
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "proactive_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "proactive.unavailable", locale
            )


class _UnavailableAuditReader:
    async def query_audit_entries(self, **kwargs: object) -> list[object]:
        del kwargs
        raise AuditReadUnavailable("audit unavailable")

    async def list_recent(self, **kwargs: object) -> list[object]:
        del kwargs
        raise AuditReadUnavailable("audit unavailable")


def test_operations_audit_unavailable_follows_server_locale() -> None:
    app = _authorized_app()
    app.state.audit_reader = _UnavailableAuditReader()
    with TestClient(app, base_url=ORIGIN) as client:
        default = client.get("/api/v1/ops/audit")
        assert default.status_code == 503
        assert default.json()["code"] == "audit_unavailable"
        assert (
            default.json()["message"]
            == SERVER_MESSAGES["ko"]["operations.audit_unavailable"]
        )

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.get("/api/v1/ops/audit")
            assert response.status_code == 503
            assert response.json()["code"] == "audit_unavailable"
            assert response.json()["message"] == translate_server_message(
                "operations.audit_unavailable", locale
            )


def test_briefing_labels_follow_server_locale() -> None:
    default = build_server_briefing_item("ready", "ko")
    assert default.kind == "server"
    assert default.title == "서버 상태"
    assert default.detail == "정상"

    for locale in LOCALES:
        for state, key in (
            ("ready", "briefing.readiness_ready"),
            ("blocked", "briefing.readiness_blocked"),
            ("stale", "briefing.readiness_stale"),
            ("missing", "briefing.readiness_missing"),
        ):
            item = build_server_briefing_item(state, locale)
            assert item.kind == "server"
            assert item.title == translate_server_message("briefing.title", locale)
            assert item.detail == translate_server_message(key, locale)

    assert build_server_briefing_item("unknown", "en").detail == "unknown"


def _neighbor(
    tokens: list[tokenize.TokenInfo], index: int, step: int
) -> tokenize.TokenInfo | None:
    position = index + step
    while 0 <= position < len(tokens):
        if tokens[position].type not in _TRIVIA_TOKENS:
            return tokens[position]
        position += step
    return None


def _is_docstring(tokens: list[tokenize.TokenInfo], index: int) -> bool:
    previous = _neighbor(tokens, index, -1)
    following = _neighbor(tokens, index, 1)
    starts_statement = previous is None or previous.type in _STATEMENT_START_TOKENS
    ends_statement = following is None or (
        following.type in {tokenize.NEWLINE, tokenize.ENDMARKER}
        or (following.type == tokenize.OP and following.string == ";")
    )
    return starts_statement and ends_statement


def _string_literals(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    literals: list[tuple[int, str]] = []
    for index, token in enumerate(tokens):
        if token.type == tokenize.STRING:
            if _is_docstring(tokens, index):
                continue
            literals.append((token.start[0], token.string))
        elif token.type == tokenize.FSTRING_MIDDLE:
            literals.append((token.start[0], token.string))
    return literals


def test_api_string_literals_have_no_unexpected_korean() -> None:
    assert API_PACKAGE_DIR.is_dir(), API_PACKAGE_DIR
    python_files = sorted(API_PACKAGE_DIR.rglob("*.py"))
    assert python_files, "expected API modules under apps/api/src/pda_api"

    discovered = {
        path.relative_to(API_PACKAGE_DIR).as_posix() for path in python_files
    }
    assert not set(KOREAN_DEFAULT_FALLBACK_FILES) - discovered, (
        "allowlisted fallback file is missing"
    )

    violations: list[str] = []
    for path in python_files:
        relative = path.relative_to(API_PACKAGE_DIR).as_posix()
        if relative in KOREAN_DEFAULT_FALLBACK_FILES:
            continue
        for line_number, literal in _string_literals(path):
            if HANGUL.search(literal):
                violations.append(f"{relative}:{line_number}: {literal}")

    assert violations == [], (
        "unexpected hardcoded Korean string literals in API modules; "
        "localize through pda_persistence.i18n instead:\n" + "\n".join(violations)
    )
