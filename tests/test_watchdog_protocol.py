import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from pda_watchdog.config import (
    WatchdogConfig,
    WatchdogConfigError,
    load_config,
    validate_serving_tls,
)
from pda_watchdog.protocol import (
    ALERT_SIGNATURE_HEADER,
    HEARTBEAT_SIGNATURE_HEADER,
    MAX_HEARTBEAT_BODY_BYTES,
    MIN_SECRET_BYTES,
    Heartbeat,
    WatchdogSecretError,
    encode_heartbeat,
    load_secret,
    require_https_url,
    sign_body,
    verify_signature,
)

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)


def heartbeat_data(**overrides):
    data = {
        "instance_id": "assistant-01",
        "schema_version": 1,
        "sequence": 1,
        "timestamp": T0.isoformat(),
        "nonce": "0123456789abcdef",
    }
    data.update(overrides)
    return data


def make_heartbeat(**overrides):
    return Heartbeat.model_validate(heartbeat_data(**overrides))


def test_heartbeat_accepts_exact_five_fields_and_encodes_deterministically():
    heartbeat = make_heartbeat()
    body = encode_heartbeat(heartbeat)
    assert body == encode_heartbeat(heartbeat)
    payload = json.loads(body)
    assert set(payload) == {
        "instance_id",
        "schema_version",
        "sequence",
        "timestamp",
        "nonce",
    }
    assert payload["instance_id"] == "assistant-01"
    assert payload["schema_version"] == 1
    assert payload["sequence"] == 1
    assert payload["nonce"] == "0123456789abcdef"
    assert len(body) <= MAX_HEARTBEAT_BODY_BYTES
    assert HEARTBEAT_SIGNATURE_HEADER == "X-PDA-Signature"
    assert ALERT_SIGNATURE_HEADER == "X-PDA-Alert-Signature"
    assert MIN_SECRET_BYTES == 32


@pytest.mark.parametrize(
    "overrides",
    [
        {"extra": "field"},
        {"instance_id": ""},
        {"instance_id": "a" * 65},
        {"instance_id": "bad id"},
        {"schema_version": 2},
        {"sequence": 0},
        {"sequence": -1},
        {"nonce": "abc"},
        {"nonce": "g" * 16},
        {"nonce": "a" * 65},
        {"timestamp": "2027-01-02T03:04:05"},
    ],
)
def test_heartbeat_rejects_invalid_payloads(overrides):
    with pytest.raises(ValidationError):
        Heartbeat.model_validate(heartbeat_data(**overrides))


def test_heartbeat_rejects_missing_fields():
    for missing in (
        "instance_id",
        "schema_version",
        "sequence",
        "timestamp",
        "nonce",
    ):
        data = heartbeat_data()
        del data[missing]
        with pytest.raises(ValidationError):
            Heartbeat.model_validate(data)


def test_heartbeat_normalizes_aware_timestamp_to_utc():
    seoul = timezone(timedelta(hours=9))
    moment = datetime(2027, 1, 2, 12, 4, 5, tzinfo=seoul)
    heartbeat = make_heartbeat(timestamp=moment.isoformat())
    assert heartbeat.timestamp == T0
    assert heartbeat.timestamp.tzinfo is UTC
    parsed = Heartbeat.model_validate_json(json.dumps(heartbeat_data()))
    assert parsed.timestamp == T0


def test_heartbeat_accepts_nonce_length_boundaries():
    assert make_heartbeat(nonce="0123456789abcdef").nonce == "0123456789abcdef"
    assert make_heartbeat(nonce="A" * 64).nonce == "A" * 64


def test_sign_and_verify_round_trip_and_rejections():
    secret = bytes(range(32))
    body = encode_heartbeat(make_heartbeat())
    signature = sign_body(secret, body)
    assert signature.startswith("v1=")
    assert len(signature) == 3 + 64
    assert verify_signature(secret, body, signature)
    assert verify_signature(secret, body, "v1=" + signature[3:].upper())

    assert not verify_signature(secret, body + b" ", signature)
    assert not verify_signature(bytes(range(1, 33)), body, signature)
    assert not verify_signature(secret, body, None)
    assert not verify_signature(secret, body, "")
    assert not verify_signature(secret, body, "v2=" + signature[3:])
    assert not verify_signature(secret, body, "v1=" + "0" * 64)
    assert not verify_signature(secret, body, "v1=" + "z" * 64)
    assert not verify_signature(secret, body, signature + "0")
    assert not verify_signature(b"", body, signature)
    with pytest.raises(ValueError):
        sign_body(b"", body)


def test_load_secret_reads_single_base64_line(tmp_path):
    secret = bytes(range(32))
    path = tmp_path / "heartbeat.secret"
    path.write_text(base64.b64encode(secret).decode("ascii") + "\n", encoding="utf-8")
    assert load_secret(path) == secret


def test_load_secret_rejects_short_invalid_and_multiline_files(tmp_path):
    short = tmp_path / "short.secret"
    short.write_text(
        base64.b64encode(b"x" * 31).decode("ascii") + "\n", encoding="utf-8"
    )
    with pytest.raises(WatchdogSecretError) as short_error:
        load_secret(short)
    assert "x" * 31 not in str(short_error.value)

    invalid = tmp_path / "invalid.secret"
    invalid.write_text("not base64!\n", encoding="utf-8")
    with pytest.raises(WatchdogSecretError):
        load_secret(invalid)

    multiline = tmp_path / "multiline.secret"
    line = base64.b64encode(b"x" * 32).decode("ascii")
    multiline.write_text(f"{line}\n{line}\n", encoding="utf-8")
    with pytest.raises(WatchdogSecretError):
        load_secret(multiline)

    empty = tmp_path / "empty.secret"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(WatchdogSecretError):
        load_secret(empty)

    with pytest.raises(WatchdogSecretError):
        load_secret(tmp_path / "missing.secret")


def test_load_secret_does_not_include_secret_value_in_error(tmp_path):
    secret_text = "SUPER_SECRET_VALUE_SHOULD_NOT_LEAK"
    path = tmp_path / "invalid.secret"
    path.write_text(secret_text + "\n", encoding="utf-8")
    with pytest.raises(WatchdogSecretError) as exc_info:
        load_secret(path)
    assert secret_text not in str(exc_info.value)
    assert base64.b64encode(secret_text.encode()).decode() not in str(exc_info.value)


def test_require_https_url_accepts_only_https_without_credentials():
    assert (
        require_https_url("https://watchdog.example.test/heartbeat")
        == "https://watchdog.example.test/heartbeat"
    )
    for url in (
        "http://watchdog.example.test/heartbeat",
        "ftp://watchdog.example.test/heartbeat",
        "https://",
        "https://user:pass@watchdog.example.test/heartbeat",
        "https://user@watchdog.example.test/heartbeat",
        " https://watchdog.example.test/heartbeat",
        "https://watchdog.example.test:notaport/heartbeat",
        "",
    ):
        with pytest.raises(ValueError):
            require_https_url(url)


def test_example_config_loads_and_uses_https_alert_webhook():
    config = load_config(ROOT / "deploy" / "watchdog.example.yaml")
    assert config.instance_id == "assistant-example"
    assert config.expected_interval_seconds == 60
    assert config.miss_threshold == 3
    assert config.listen_host == "127.0.0.1"
    assert config.trust_proxy_tls_header is True
    assert config.alert_webhook_url.startswith("https://")
    assert config.heartbeat_secret_ref.is_absolute()
    assert config.alert_secret_ref.is_absolute()
    assert config.emitter is not None
    assert config.emitter.heartbeat_url.startswith("https://")


def test_config_resolves_relative_paths_against_config_directory(tmp_path):
    path = tmp_path / "watchdog.yaml"
    path.write_text(
        "instance_id: assistant-01\n"
        "expected_interval_seconds: 30\n"
        "miss_threshold: 2\n"
        "heartbeat_secret_ref: secrets/heartbeat\n"
        "alert_secret_ref: secrets/alert\n"
        "alert_webhook_url: https://alerts.example.test/hook\n"
        "state_file: state/watchdog.json\n"
        "tls_certfile: tls/cert.pem\n"
        "tls_keyfile: tls/key.pem\n"
        "emitter:\n"
        "  heartbeat_url: https://watchdog.example.test/heartbeat\n"
        "  instance_id: assistant-01\n"
        "  heartbeat_secret_ref: secrets/heartbeat\n"
        "  sequence_file: state/sequence.json\n",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.heartbeat_secret_ref == tmp_path / "secrets" / "heartbeat"
    assert config.alert_secret_ref == tmp_path / "secrets" / "alert"
    assert config.state_file == tmp_path / "state" / "watchdog.json"
    assert config.tls_certfile == tmp_path / "tls" / "cert.pem"
    assert config.tls_keyfile == tmp_path / "tls" / "key.pem"
    assert config.emitter is not None
    assert config.emitter.heartbeat_secret_ref == tmp_path / "secrets" / "heartbeat"
    assert config.emitter.sequence_file == tmp_path / "state" / "sequence.json"


@pytest.mark.parametrize(
    "content",
    [
        "not: [valid",
        "- just a list",
        (
            "instance_id: assistant-01\n"
            "expected_interval_seconds: 30\n"
            "miss_threshold: 2\n"
            "heartbeat_secret_ref: heartbeat\n"
            "alert_secret_ref: alert\n"
            "alert_webhook_url: http://alerts.example.test/hook\n"
            "state_file: state.json\n"
        ),
        (
            "instance_id: assistant-01\n"
            "expected_interval_seconds: 30\n"
            "miss_threshold: 2\n"
            "heartbeat_secret_ref: heartbeat\n"
            "alert_secret_ref: alert\n"
            "alert_webhook_url: https://alerts.example.test/hook\n"
            "state_file: state.json\n"
            "unexpected: true\n"
        ),
        (
            "instance_id: assistant-01\n"
            "expected_interval_seconds: 0\n"
            "miss_threshold: 2\n"
            "heartbeat_secret_ref: heartbeat\n"
            "alert_secret_ref: alert\n"
            "alert_webhook_url: https://alerts.example.test/hook\n"
            "state_file: state.json\n"
        ),
    ],
)
def test_config_rejects_invalid_files(tmp_path, content):
    path = tmp_path / "watchdog.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(WatchdogConfigError):
        load_config(path)


def test_config_missing_file_raises_safe_error(tmp_path):
    with pytest.raises(WatchdogConfigError):
        load_config(tmp_path / "missing.yaml")


def test_config_rejects_shared_secret_refs_and_partial_tls():
    base = {
        "instance_id": "assistant-01",
        "expected_interval_seconds": 30,
        "miss_threshold": 2,
        "heartbeat_secret_ref": "secrets/shared",
        "alert_secret_ref": "secrets/shared",
        "alert_webhook_url": "https://alerts.example.test/hook",
        "state_file": "state.json",
    }
    with pytest.raises(ValidationError):
        WatchdogConfig.model_validate(base)
    with pytest.raises(ValidationError):
        WatchdogConfig.model_validate(
            {
                **base,
                "alert_secret_ref": "secrets/alert",
                "tls_certfile": "tls/cert.pem",
            }
        )
    with pytest.raises(ValidationError):
        WatchdogConfig.model_validate(
            {
                **base,
                "alert_secret_ref": "secrets/alert",
                "tls_keyfile": "tls/key.pem",
            }
        )


def test_serving_tls_requires_cert_files_or_trusted_proxy():
    base = WatchdogConfig.model_validate(
        {
            "instance_id": "assistant-01",
            "expected_interval_seconds": 30,
            "miss_threshold": 2,
            "heartbeat_secret_ref": "secrets/heartbeat",
            "alert_secret_ref": "secrets/alert",
            "alert_webhook_url": "https://alerts.example.test/hook",
            "state_file": "state.json",
        }
    )
    with pytest.raises(WatchdogConfigError):
        validate_serving_tls(base)
    validate_serving_tls(base.model_copy(update={"trust_proxy_tls_header": True}))
    validate_serving_tls(
        base.model_copy(
            update={
                "tls_certfile": Path("tls/cert.pem"),
                "tls_keyfile": Path("tls/key.pem"),
            }
        )
    )
