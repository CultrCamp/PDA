"""Size limits and deterministic truncation for captured payloads (issue #200)."""

from __future__ import annotations

import json
from uuid import uuid4

from pda_persistence.capture_limits import (
    DEFAULT_CAPTURE_STEP_MAX_BYTES,
    DEFAULT_CAPTURE_TOTAL_MAX_BYTES,
    MAX_CAPTURE_MAX_BYTES,
    MIN_CAPTURE_MAX_BYTES,
    TRUNCATION_REASON_STEP_SIZE_LIMIT,
    canonical_json,
    prepare_capture_payload,
    truncate_body,
)
from pda_providers.capture import CaptureComponent, CaptureKind, CaptureLocation


def _component(
    body: object,
    *,
    kind: CaptureKind = "conversation_history",
    location: CaptureLocation = "messages",
    chars: int | None = None,
    tokens: int = 3,
    token_offset: int = 0,
    ref: dict[str, object] | None = None,
) -> CaptureComponent:
    if chars is None:
        chars = len(body) if isinstance(body, str) else len(canonical_json(body))
    return CaptureComponent(
        location=location,
        kind=kind,
        chars=chars,
        tokens=tokens,
        token_offset=token_offset,
        body=body,
        ref=ref or {"turn_id": str(uuid4()), "message_index": 0},
    )


def test_default_limit_constants() -> None:
    assert DEFAULT_CAPTURE_STEP_MAX_BYTES == 262_144
    assert DEFAULT_CAPTURE_TOTAL_MAX_BYTES == 52_428_800
    assert MIN_CAPTURE_MAX_BYTES == 64
    assert MAX_CAPTURE_MAX_BYTES == 2_147_483_647
    assert TRUNCATION_REASON_STEP_SIZE_LIMIT == "step_size_limit"


def test_canonical_json_is_compact_and_preserves_unicode() -> None:
    value = {"b": 1, "a": "한글\n"}
    assert canonical_json(value) == '{"b":1,"a":"한글\\n"}'


def test_payload_within_limit_is_not_truncated() -> None:
    components = [
        _component("hello", chars=5, tokens=2, token_offset=0),
        _component(
            {"type": "function", "function": {"name": "lookup"}},
            kind="tool_definition",
            location="tools",
            chars=42,
            tokens=4,
            token_offset=2,
        ),
    ]
    prepared = prepare_capture_payload(components, step_max_bytes=10_000)
    assert prepared.truncated is False
    assert prepared.truncation_reason is None
    assert prepared.stored_bytes == len(prepared.encoded_json.encode("utf-8"))
    payload = json.loads(prepared.encoded_json)
    assert payload["schema_version"] == 1
    assert payload["components"][0]["body"] == "hello"
    assert payload["components"][0]["truncated"] is False
    assert payload["components"][0]["chars"] == 5
    assert payload["components"][0]["tokens"] == 2
    assert payload["components"][0]["token_offset"] == 0
    assert payload["components"][1]["body"] == {
        "type": "function",
        "function": {"name": "lookup"},
    }


def test_truncate_body_handles_multibyte_and_json_escapes() -> None:
    body = '가나다"\\\n\x00' * 20
    for budget in (0, 1, 2, 3, 10, 25, 64):
        result = truncate_body(body, budget)
        assert isinstance(result, str)
        serialized = canonical_json(result)
        if budget < 2:
            assert result == ""
        else:
            assert len(serialized.encode("utf-8")) <= budget
            assert body.startswith(result)
    assert truncate_body("hello", 7) == "hello"
    assert truncate_body("hello", 4) == "he"


def test_oversized_string_body_truncates_without_changing_metadata() -> None:
    original = "가" * 500 + '"quote"\n' + "x" * 500
    component = _component(
        original,
        chars=len(original),
        tokens=123,
        token_offset=7,
        ref={"turn_id": "turn-1", "message_index": 3},
    )
    prepared = prepare_capture_payload([component], step_max_bytes=256)
    assert prepared.truncated is True
    assert prepared.truncation_reason == "step_size_limit"
    assert prepared.stored_bytes == len(prepared.encoded_json.encode("utf-8"))
    assert prepared.stored_bytes <= 256
    payload = json.loads(prepared.encoded_json)
    item = payload["components"][0]
    assert item["truncated"] is True
    assert isinstance(item["body"], str)
    assert original.startswith(item["body"])
    assert len(item["body"]) < len(original)
    assert item["chars"] == len(original)
    assert item["tokens"] == 123
    assert item["token_offset"] == 7
    assert item["ref"] == {"turn_id": "turn-1", "message_index": 3}


def test_water_fill_keeps_small_components_and_truncates_large_body() -> None:
    small = _component("small", tokens=1)
    large = _component("x" * 5_000, tokens=50, token_offset=1)
    prepared = prepare_capture_payload([small, large], step_max_bytes=800)
    assert prepared.truncated is True
    assert prepared.stored_bytes <= 800
    assert prepared.stored_bytes >= 790
    payload = json.loads(prepared.encoded_json)
    assert payload["components"][0]["body"] == "small"
    assert payload["components"][0]["truncated"] is False
    assert payload["components"][1]["truncated"] is True
    body = payload["components"][1]["body"]
    assert isinstance(body, str)
    assert ("x" * 5_000).startswith(body)
    assert len(body) > 0


def test_object_and_list_bodies_truncate_string_leaves_and_stay_valid() -> None:
    body = {
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "d" * 2_000,
            "parameters": {
                "type": "object",
                "properties": {"q": {"type": "string"}},
            },
        },
        "notes": ["short", "n" * 2_000],
    }
    prepared = prepare_capture_payload(
        [_component(body, kind="tool_definition", location="tools")],
        step_max_bytes=512,
    )
    assert prepared.truncated is True
    assert prepared.stored_bytes <= 512
    payload = json.loads(prepared.encoded_json)
    result = payload["components"][0]["body"]
    assert payload["components"][0]["truncated"] is True
    assert isinstance(result, dict)
    assert result["type"] == "function"
    function = result["function"]
    assert isinstance(function, dict)
    assert function["name"] == "lookup"
    assert len(function["description"]) < 2_000
    notes = result["notes"]
    assert isinstance(notes, list)
    assert notes[0] == "short"
    assert len(notes[1]) < 2_000


def test_truncate_body_falls_back_to_string_prefix_when_structure_overflows() -> None:
    body = {"a": "x"}
    result = truncate_body(body, 6)
    assert isinstance(result, str)
    serialized = canonical_json(result)
    assert len(serialized.encode("utf-8")) <= 6
    assert canonical_json(body).startswith(result)


def test_metadata_overflow_uses_wire_order_prefix_fallback() -> None:
    components = [
        _component(
            "body-" + str(index),
            ref={"turn_id": "t" * 80, "message_index": index},
            token_offset=index,
        )
        for index in range(5)
    ]
    prepared = prepare_capture_payload(components, step_max_bytes=500)
    assert prepared.truncated is True
    assert prepared.truncation_reason == "step_size_limit"
    assert prepared.stored_bytes <= 500
    payload = json.loads(prepared.encoded_json)
    kept = payload["components"]
    assert 0 < len(kept) < len(components)
    assert [item["ref"]["message_index"] for item in kept] == list(range(len(kept)))
    for item in kept:
        assert item["body"] == ""
        assert item["truncated"] is True
    assert all(item["ref"]["turn_id"] == "t" * 80 for item in kept)


def test_truncate_body_primitives_keep_when_fitting_else_empty() -> None:
    assert truncate_body(123, 3) == 123
    assert truncate_body(123, 2) == ""
    assert truncate_body(True, 4) is True
    assert truncate_body(None, 4) is None
    assert truncate_body(1.5, 2) == ""
