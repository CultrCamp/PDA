"""Tests for allowlist-first redaction and log-injection prevention (LOG-05)."""

from __future__ import annotations

import asyncio

import pytest

from pda_logging.redaction import (
    SAFE_ERROR_CODES,
    classify_exception,
    enforce_field_length,
    enforce_line_bytes,
    filter_allowed_fields,
    redact_path,
    redact_sensitive_text,
    sanitize_control_chars,
    sanitize_fields,
)

SYNTHETIC_SECRET = "synthetic-secret-value"


def test_filter_allowed_fields_drops_disallowed_and_forbidden_keys() -> None:
    fields = {
        "event": "chat.turn.completed",
        "turn": 3,
        "password": "synthetic-password",
        "access_token": "synthetic-token",
        "client_secret": "synthetic-secret",
        "api_key": "synthetic-api-key",
        "authorization": "Bearer synthetic",
        "cookie": "session=synthetic",
        "headers": {"Authorization": "Bearer synthetic"},
        "query": "token=synthetic",
        "raw_url": "https://example.invalid/path?token=synthetic",
        "prompt": "synthetic prompt",
        "system_prompt": "synthetic system prompt",
        "user_message": "synthetic user message",
        "assistant_response": "synthetic assistant response",
        "audio_base64": "QUJD" * 20,
        "image_base64": "REVG" * 20,
        "result_sha256": "a" * 64,
        "content_sha256": "b" * 64,
        "traceback": "Traceback (most recent call last): synthetic",
        "exc_text": "RuntimeError: synthetic",
        "extra_field": "dropped",
    }

    sanitized, redacted_count = filter_allowed_fields(
        fields,
        allowed_keys=["event", "turn", "password", "system_prompt"],
    )

    assert sanitized == {"event": "chat.turn.completed", "turn": 3}
    assert redacted_count == len(fields) - 2

    without_allowlist, count_without_allowlist = filter_allowed_fields(
        {
            "event": "x",
            "count": 2,
            "token": "synthetic",
            "output_sha256": "c" * 64,
        }
    )
    assert without_allowlist == {"event": "x", "count": 2}
    assert count_without_allowlist == 2


def test_sanitize_fields_tracks_dropped_fields() -> None:
    result = sanitize_fields(
        {
            "event": "x",
            "password": "synthetic",
            "extra": "dropped",
        },
        allowed_keys=["event", "password"],
    )

    assert result == {"event": "x", "redacted_field_count": 2}
    assert "password" not in result
    assert "extra" not in result


def test_system_prompt_and_binary_payload_keys_are_dropped() -> None:
    result = sanitize_fields(
        {
            "system_prompt": "synthetic system prompt",
            "user_message": "synthetic user message",
            "assistant_response": "synthetic assistant response",
            "audio_base64": "QUJD" * 30,
            "image_base64": "REVG" * 30,
            "result_sha256": "f" * 64,
            "event": "chat.turn.completed",
        }
    )

    assert result == {
        "event": "chat.turn.completed",
        "redacted_field_count": 6,
    }
    rendered = str(result)
    assert "synthetic system prompt" not in rendered
    assert "synthetic user message" not in rendered
    assert "synthetic assistant response" not in rendered
    assert "QUJD" not in rendered
    assert "REVG" not in rendered
    assert "f" * 64 not in rendered


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/home/synthetic-user/Documents/secret.txt", "secret.txt"),
        ("/var/log/pda/app.log", "app.log"),
        (
            "/Users/synthetic-user/Library/Preferences/com.example.plist",
            "com.example.plist",
        ),
        (
            r"C:\Users\synthetic-user\AppData\Local\pda\config.yaml",
            "config.yaml",
        ),
        (r"\\fileserver\share\private\report.pdf", "report.pdf"),
    ],
)
def test_redact_path_reduces_absolute_paths_to_basename(
    raw: str,
    expected: str,
) -> None:
    redacted = redact_path(raw)

    assert redacted == expected
    assert "synthetic-user" not in redacted
    assert "/" not in redacted
    assert "\\" not in redacted


@pytest.mark.parametrize(
    "raw",
    [
        "/home/synthetic-user",
        "/Users/synthetic-user",
        r"C:\Users\synthetic-user",
        r"\\fileserver\share",
    ],
)
def test_redact_path_hides_home_and_share_roots(raw: str) -> None:
    redacted = redact_path(raw)

    assert redacted == "<path>"
    assert "synthetic-user" not in redacted
    assert "fileserver" not in redacted


def test_redact_path_redacts_embedded_absolute_paths() -> None:
    text = (
        "failed to open /home/synthetic-user/.ssh/id_rsa and "
        r"C:\Users\synthetic-user\secret.txt"
    )
    redacted = redact_path(text)

    assert "synthetic-user" not in redacted
    assert "/home" not in redacted
    assert "C:\\Users" not in redacted
    assert "id_rsa" in redacted
    assert "secret.txt" in redacted


def test_sanitize_control_chars_neutralizes_log_injection() -> None:
    raw = "ok\r\nERROR forged\n\t\u0000\u001b[31m\u0085\u2028\u2029"
    sanitized = sanitize_control_chars(raw)

    assert "\n" not in sanitized
    assert "\r" not in sanitized
    assert "\t" not in sanitized
    assert "\x00" not in sanitized
    assert "\x1b" not in sanitized
    assert "\x85" not in sanitized
    assert "\u2028" not in sanitized
    assert "\u2029" not in sanitized
    assert sanitized.startswith("ok")

    fields = sanitize_fields({"event": "ok\nERROR forged\r\nuser=admin"})
    assert "\n" not in fields["event"]
    assert "\r" not in fields["event"]


def test_sanitize_fields_redacts_sensitive_string_values() -> None:
    jwt = (
        "eyJhbGciOiJIUzI1NiJ9."
        "eyJzdWIiOiJzeW50aGV0aWMifQ."
        "synthetic_signature_123"
    )
    base64_payload = "QUJD" * 20
    raw_url = "https://example.invalid/api/items?token=synthetic&query=secret"
    raw_sha256 = "a" * 64

    result = sanitize_fields(
        {
            "url_value": f"GET {raw_url} failed",
            "auth_value": f"Authorization: Bearer {SYNTHETIC_SECRET}",
            "jwt_value": f"token={jwt}",
            "api_value": f"api_key={SYNTHETIC_SECRET}",
            "audio_value": f"data:audio/wav;base64,{base64_payload}",
            "blob_value": base64_payload,
            "path_value": "/home/synthetic-user/private.txt",
            "win_path_value": r"C:\Users\synthetic-user\AppData\secret.txt",
            "hash_value": f"result_sha256={raw_sha256}",
            "plain": "safe",
        },
        allowed_keys=[
            "url_value",
            "auth_value",
            "jwt_value",
            "api_value",
            "audio_value",
            "blob_value",
            "path_value",
            "win_path_value",
            "hash_value",
            "plain",
        ],
    )

    assert result["plain"] == "safe"

    assert "<url>" in result["url_value"]
    assert "example.invalid" not in result["url_value"]
    assert SYNTHETIC_SECRET not in result["url_value"]

    assert "<redacted>" in result["auth_value"]
    assert SYNTHETIC_SECRET not in result["auth_value"]

    assert "<redacted>" in result["jwt_value"]
    assert "eyJ" not in result["jwt_value"]
    assert "synthetic_signature" not in result["jwt_value"]

    assert "<redacted>" in result["api_value"]
    assert SYNTHETIC_SECRET not in result["api_value"]

    assert "<redacted-data-uri>" in result["audio_value"]
    assert "data:audio" not in result["audio_value"]
    assert base64_payload not in result["audio_value"]

    assert result["blob_value"] == "<redacted-base64>"

    assert result["path_value"] == "private.txt"
    assert result["win_path_value"] == "secret.txt"
    for path_value in (result["path_value"], result["win_path_value"]):
        assert "synthetic-user" not in path_value
        assert "/home" not in path_value
        assert "C:\\Users" not in path_value

    assert "<redacted-hash>" in result["hash_value"]
    assert raw_sha256 not in result["hash_value"]


def test_headers_and_cookies_are_stripped_from_fields_and_values() -> None:
    result = sanitize_fields(
        {
            "headers": {"Authorization": "Bearer synthetic-header-token"},
            "cookie": "session=synthetic-cookie-value",
            "detail": (
                "Cookie: session=synthetic-cookie-value; "
                "csrftoken=synthetic-csrf"
            ),
        }
    )

    assert "headers" not in result
    assert "cookie" not in result
    rendered = str(result)
    assert "synthetic-header-token" not in rendered
    assert "synthetic-cookie-value" not in rendered
    assert "synthetic-csrf" not in rendered
    assert result["redacted_field_count"] == 2


def test_enforce_field_length_returns_safe_summary() -> None:
    raw = "sensitive-" * 100
    result = enforce_field_length(raw, max_field_length=32)

    assert len(result) <= 32
    assert "sensitive-" not in result
    assert "truncated" in result
    assert str(len(raw)) in result
    assert enforce_field_length("short", 32) == "short"


def test_sanitize_fields_applies_max_field_length_without_raw_slice() -> None:
    raw = "long-field-value " * 300
    result = sanitize_fields({"detail": raw}, max_field_length=64)

    assert len(result["detail"]) <= 64
    assert "long-field-value" not in result["detail"]
    assert "truncated" in result["detail"]
    assert str(len(raw)) in result["detail"]


def test_enforce_line_bytes_returns_safe_summary_within_budget() -> None:
    line = "{" + '"detail":"' + ("한" * 100) + '"}'
    result = enforce_line_bytes(line, max_line_bytes=64)

    assert len(result.encode("utf-8")) <= 64
    assert "한" not in result
    assert "truncated" in result
    assert str(len(line.encode("utf-8"))) in result
    assert enforce_line_bytes("short", 64) == "short"

    fallback = enforce_line_bytes(
        "x" * 100,
        max_line_bytes=32,
        fallback_summary="<safe-summary>",
    )
    assert fallback == "<safe-summary>"
    assert len(fallback.encode("utf-8")) <= 32

    short_budget = enforce_line_bytes(
        "x" * 100,
        max_line_bytes=8,
        fallback_summary="<safe-summary>",
    )
    assert len(short_budget.encode("utf-8")) <= 8
    assert "x" not in short_budget
    assert "safe" in short_budget


class SyntheticExternalError(Exception):
    """Test-only exception carrying a sensitive synthetic message."""


def test_classify_exception_never_exposes_external_message_or_traceback() -> None:
    secret_message = (
        "synthetic-secret-message /home/synthetic-user "
        "token=abc123 traceback=frame"
    )
    exc = SyntheticExternalError(secret_message)

    name, code = classify_exception(exc)

    assert name == "SyntheticExternalError"
    assert code == "internal_error"
    assert code in SAFE_ERROR_CODES
    assert secret_message not in name
    assert secret_message not in code
    assert "synthetic-secret" not in name + code
    assert "token=" not in name + code


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (TimeoutError("synthetic timeout"), "timeout"),
        (PermissionError("synthetic permission"), "permission_denied"),
        (FileNotFoundError("synthetic missing"), "not_found"),
        (ConnectionResetError("synthetic connection"), "connection_error"),
        (ValueError("synthetic value"), "validation_error"),
        (RuntimeError("synthetic runtime"), "internal_error"),
        (asyncio.CancelledError("synthetic cancel"), "cancelled"),
    ],
)
def test_classify_exception_maps_to_safe_codes(
    exc: BaseException,
    expected_code: str,
) -> None:
    name, code = classify_exception(exc)

    assert name == type(exc).__name__
    assert code == expected_code
    assert code in SAFE_ERROR_CODES
    assert "synthetic" not in name
    assert "synthetic" not in code


def test_classify_exception_respects_safe_default_reason_only() -> None:
    _, code = classify_exception(
        SyntheticExternalError("synthetic"),
        default_reason="logging_sink_failed",
    )
    assert code == "logging_sink_failed"

    _, invalid_default_code = classify_exception(
        RuntimeError("synthetic"),
        default_reason="not_a_safe_code",
    )
    assert invalid_default_code == "internal_error"


def test_safe_error_codes_include_required_codes() -> None:
    required = {
        "invalid_config",
        "timeout",
        "cancelled",
        "permission_denied",
        "not_found",
        "connection_error",
        "validation_error",
        "rate_limited",
        "internal_error",
        "tool_outcome_unknown",
        "audit_write_failed",
        "logging_sink_failed",
        "logging_content_sink_unavailable",
        "logging_config_backfill_skipped",
    }
    assert required <= SAFE_ERROR_CODES


def test_redact_path_redacts_urls_with_query_tokens() -> None:
    raw = (
        "GET https://example.invalid/callback?access_token=synthetic-token "
        "failed"
    )
    redacted = redact_path(raw)

    assert "<url>" in redacted
    assert "example.invalid" not in redacted
    assert "synthetic-token" not in redacted
    assert "access_token" not in redacted

    bare = redact_path("https://example.invalid/path?token=synthetic")
    assert bare == "<url>"


@pytest.mark.parametrize(
    "value",
    [
        "550e8400-e29b-41d4-a716-446655440000",
        "550E8400-E29B-41D4-A716-446655440000",
        "notifications_send_message",
        "logging_content_sink_unavailable",
        "tool_outcome_unknown",
        "some-kebab-case-tool-identifier",
        "Context7-get-upgrade-guide",
        "Context7-resolve-library-id",
        "UPPERCASE_IDENTIFIER_WITHOUT_LOWERCASE",
    ],
)
def test_sanitize_fields_preserves_safe_identifiers(value: str) -> None:
    result = sanitize_fields(
        {
            "request_id": value,
            "tool_name": value,
            "error_code": value,
        }
    )

    assert result["request_id"] == value
    assert result["tool_name"] == value
    assert result["error_code"] == value


def test_sanitize_fields_still_redacts_real_base64_blobs() -> None:
    payload = "SGVsbG8gV29ybGQh" * 3

    result = sanitize_fields({"payload": payload})

    assert result["payload"] == "<redacted-base64>"


def test_hash_placeholder_stays_readable_while_real_hashes_are_redacted() -> None:
    placeholder = redact_sensitive_text(
        "chat_tool_call tool_id=x outcome=succeeded result_sha256=-"
    )
    assert placeholder.endswith("result_sha256=-")

    real = redact_sensitive_text("chat_tool_call result_sha256=" + "a" * 64)
    assert "a" * 64 not in real
    assert "result_sha256=<redacted-hash>" in real


def test_sanitize_control_chars_escapes_lone_surrogates() -> None:
    sanitized = sanitize_control_chars("file-\ud800-name")

    assert "\ud800" not in sanitized
    assert sanitized == "file-\\ud800-name"


def test_enforce_line_bytes_handles_lone_surrogates() -> None:
    line = '{"path":"C:\\\\Users\\\\user\\\\' + "\ud800" + '.txt"}'

    short = enforce_line_bytes(line, max_line_bytes=256)
    assert "\ud800" not in short
    assert "\\ud800" in short
    assert len(short.encode("utf-8")) <= 256

    truncated = enforce_line_bytes(line + "x" * 500, max_line_bytes=32)
    assert len(truncated.encode("utf-8")) <= 32
    assert "truncated" in truncated

    summary = enforce_line_bytes(
        "x" * 100,
        max_line_bytes=64,
        fallback_summary="bad-\ud800-summary",
    )
    assert "\ud800" not in summary
    assert len(summary.encode("utf-8")) <= 64


def test_sanitize_fields_sanitizes_object_class_name() -> None:
    evil_type = type("Evil\nClass\r\x1b[31m", (), {})
    instance = evil_type()

    result = sanitize_fields({"detail": instance})

    detail = result["detail"]
    assert detail.startswith("<redacted-object:Evil")
    assert "\n" not in detail
    assert "\r" not in detail
    assert "\x1b" not in detail
    assert "\\nClass" in detail


@pytest.mark.parametrize(
    "key",
    [
        "token_count",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "total_tokens",
        "token_limit",
        "max_tokens",
    ],
)
def test_llm_token_metrics_are_preserved(key: str) -> None:
    result = sanitize_fields({key: 42})

    assert result == {key: 42}


@pytest.mark.parametrize(
    "key",
    [
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "session_token",
        "api_token",
        "bearer_token",
    ],
)
def test_token_secret_keys_are_stripped(key: str) -> None:
    result = sanitize_fields({key: "synthetic-token-value", "event": "x"})

    assert result == {"event": "x", "redacted_field_count": 1}
    assert "synthetic-token-value" not in str(result)


@pytest.mark.parametrize(
    "key",
    [
        "session",
        "session_id",
        "sessionId",
        "credentials",
        "credential",
        "auth",
        "private_key",
        "privateKey",
        "access_key",
        "accessKey",
        "signature",
        "email",
        "emailAddress",
        "dsn",
        "response_body",
        "responseBody",
        "request_body",
        "requestBody",
    ],
)
def test_sensitive_identity_and_credential_keys_are_stripped(key: str) -> None:
    result = sanitize_fields({key: "synthetic-sensitive-value", "event": "x"})

    assert result == {"event": "x", "redacted_field_count": 1}
    assert "synthetic-sensitive-value" not in str(result)


def test_safe_auth_identifier_keys_are_preserved_but_session_id_stays_stripped() -> (
    None
):
    session_id = "11111111-1111-4111-8111-111111111111"
    device_id = "22222222-2222-4222-8222-222222222222"
    result = sanitize_fields(
        {
            "auth_session_id": session_id,
            "auth_device_id": device_id,
            "session_id": session_id,
            "event": "x",
        }
    )

    assert result["auth_session_id"] == session_id
    assert result["auth_device_id"] == device_id
    assert "session_id" not in result
    assert result["redacted_field_count"] == 1


def test_sanitize_fields_handles_nested_mappings_and_lists() -> None:
    result = sanitize_fields(
        {
            "nested": {
                "event": "inner",
                "password": "synthetic-password",
                "items": [
                    "safe",
                    "https://example.invalid/?token=synthetic",
                    "/home/synthetic-user/file.txt",
                ],
            }
        }
    )

    nested = result["nested"]
    assert nested["event"] == "inner"
    assert "password" not in nested
    assert nested["redacted_field_count"] == 1
    items = nested["items"]
    assert items[0] == "safe"
    assert "<url>" in items[1]
    assert "synthetic" not in items[1]
    assert items[2] == "file.txt"


def test_sanitize_fields_handles_cycles() -> None:
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic

    result = sanitize_fields({"cyclic": cyclic})
    assert result["cyclic"] == {"self": "<redacted:cycle>"}

    cyclic_list: list[object] = []
    cyclic_list.append(cyclic_list)

    result_list = sanitize_fields({"items": cyclic_list})
    assert result_list["items"] == ["<redacted:cycle>"]


def test_sanitize_fields_handles_nesting_depth_limit() -> None:
    deep: dict[str, object] = {"leaf": "value"}
    for _ in range(6):
        deep = {"next": deep}

    result = sanitize_fields({"deep": deep})

    node: object = result["deep"]
    for _ in range(3):
        assert isinstance(node, dict)
        node = node["next"]
    assert isinstance(node, dict)
    assert node["next"] == "<redacted:nesting>"


def test_sanitize_fields_handles_bytes_exceptions_and_unknown_objects() -> None:
    class SyntheticFailure(Exception):
        pass

    result = sanitize_fields(
        {
            "raw_bytes": b"synthetic-bytes",
            "raw_bytearray": bytearray(b"synthetic-bytes"),
            "raw_memoryview": memoryview(b"synthetic-bytes"),
            "error": SyntheticFailure("synthetic secret message"),
            "unknown": object(),
            "nan": float("nan"),
            "inf": float("inf"),
        }
    )

    assert result["raw_bytes"] == "<redacted-bytes:len=15>"
    assert result["raw_bytearray"] == "<redacted-bytes:len=15>"
    assert result["raw_memoryview"] == "<redacted-bytes:len=15>"
    assert result["error"] == "<exception:SyntheticFailure:internal_error>"
    assert result["unknown"] == "<redacted-object:object>"
    assert result["nan"] == "<non-finite-float>"
    assert result["inf"] == "<non-finite-float>"
    rendered = str(result)
    assert "synthetic-bytes" not in rendered
    assert "synthetic secret message" not in rendered
