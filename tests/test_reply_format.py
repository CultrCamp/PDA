import io
import json
from collections.abc import Iterator

import pytest

from pda_agent_runtime.reply_format import (
    ReplyDelta,
    ReplyParseDiagnostics,
    ReplyRecoveryPath,
    ReplyStreamParser,
    raw_jsonc_dedup_key,
)
from pda_logging import (
    LoggingRuntimeConfig,
    LogLevel,
    configure_logging,
    shutdown_logging,
)
from pda_logging.context import clear_trace
from pda_logging.testing import (
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()

EXPECTED_LOG_FIELDS = frozenset(
    {
        "version",
        "chat_present",
        "chat_length",
        "voice_present",
        "voice_length",
        "chat_voice_mirrored",
        "parts_count",
        "parts_type_counts",
        "parts_valid",
        "legacy_widget_present",
        "legacy_widget_ignored",
        "parts_error",
        "mode",
        "recovery_path",
    }
)


def parse(chunks: list[str]) -> tuple[list[ReplyDelta], str, str]:
    parser = ReplyStreamParser()
    deltas: list[ReplyDelta] = []
    for chunk in chunks:
        deltas.extend(parser.feed(chunk))
    finish = parser.finish()
    deltas.extend(finish.deltas)
    return deltas, finish.content.chat, finish.content.voice


def parse_with_diagnostics(
    chunks: list[str],
) -> tuple[list[ReplyDelta], str, str, ReplyParseDiagnostics]:
    parser = ReplyStreamParser()
    deltas: list[ReplyDelta] = []
    for chunk in chunks:
        deltas.extend(parser.feed(chunk))
    finish = parser.finish()
    deltas.extend(finish.deltas)
    return (
        deltas,
        finish.content.chat,
        finish.content.voice,
        finish.diagnostics,
    )


def joined(deltas: list[ReplyDelta], field: str) -> str:
    return "".join(delta.text for delta in deltas if delta.field == field)


SAFE_LOG_STRINGS = frozenset(
    {
        "detect",
        "json",
        "plain",
        "json_ok",
        "plain_text_fallback",
        "parts_error_text_fallback",
        "parts_text_derived",
        "chat_voice_mirrored",
        "empty_reply_fallback",
        "json_raw_text_fallback",
        "text",
        "widget",
        "unknown",
    }
)


def collect_nested_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        collected: list[str] = []
        for key, item in value.items():
            collected.extend(collect_nested_strings(key))
            collected.extend(collect_nested_strings(item))
        return collected
    if isinstance(value, (list, tuple)):
        collected = []
        for item in value:
            collected.extend(collect_nested_strings(item))
        return collected
    return []


def assert_no_raw_text(
    diagnostics: ReplyParseDiagnostics, *raw_texts: str
) -> None:
    fields = diagnostics.to_log_fields()
    assert set(fields) == EXPECTED_LOG_FIELDS
    serialized = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    rendered = repr(diagnostics)
    nested_strings = collect_nested_strings(fields)
    for raw in raw_texts:
        assert raw not in serialized
        assert raw not in rendered
        assert all(raw not in text for text in nested_strings)
    for text in nested_strings:
        assert text in SAFE_LOG_STRINGS or text in EXPECTED_LOG_FIELDS


def test_streams_chat_and_voice_from_jsonc_envelope() -> None:
    text = (
        "```jsonc\n"
        "// response envelope\n"
        "{\n"
        '  "chat": "오늘 사용한 금액은 15,600원 이에요",\n'
        '  "voice": "오늘 사용한 금액은 일만오천, 육백원 이에요",\n'
        '  "widget": [],\n'
        "}\n"
        "```"
    )
    deltas, chat, voice = parse([text])
    assert chat == "오늘 사용한 금액은 15,600원 이에요"
    assert voice == "오늘 사용한 금액은 일만오천, 육백원 이에요"
    assert joined(deltas, "chat") == chat
    assert joined(deltas, "voice") == voice


def test_character_by_character_streaming_matches_single_chunk() -> None:
    text = '{"chat":"a\\"b\\\\c\\nd","voice":"\\uD83D\\uDE00 \\uAC00","widget":[]}'
    whole_deltas, whole_chat, whole_voice = parse([text])
    char_deltas, char_chat, char_voice = parse(list(text))
    assert (char_chat, char_voice) == (whole_chat, whole_voice)
    assert (char_chat, char_voice) == ('a"b\\c\nd', "😀 가")
    assert joined(char_deltas, "chat") == char_chat
    assert joined(char_deltas, "voice") == char_voice
    assert joined(whole_deltas, "chat") == whole_chat
    assert joined(whole_deltas, "voice") == whole_voice


def test_supports_field_order_nested_widget_and_comments() -> None:
    text = (
        '/* lead */ {"voice": "먼저", "widget": [1, {"a": "x\\"y"}], '
        '"chat": "나중"} // tail'
    )
    deltas, chat, voice = parse(list(text))
    assert chat == "나중"
    assert voice == "먼저"
    assert joined(deltas, "chat") == chat
    assert joined(deltas, "voice") == voice


def test_plain_text_fallback_streams_as_chat_and_voice() -> None:
    deltas, chat, voice = parse(["tool ", "result"])
    assert chat == "tool result"
    assert voice == "tool result"
    assert joined(deltas, "chat") == "tool result"
    assert joined(deltas, "voice") == "tool result"


def test_missing_voice_falls_back_to_chat() -> None:
    deltas, chat, voice = parse(['{"chat": "안녕하세요", "widget": []}'])
    assert chat == "안녕하세요"
    assert voice == "안녕하세요"
    assert joined(deltas, "chat") == "안녕하세요"
    assert joined(deltas, "voice") == "안녕하세요"


def test_json_object_without_chat_fields_falls_back_to_raw_text() -> None:
    raw = '{"tool": "lookup", "arguments": {"id": 1}}'
    deltas, chat, voice = parse([raw])
    assert chat == raw
    assert voice == raw
    assert joined(deltas, "chat") == raw
    assert joined(deltas, "voice") == raw


def test_empty_reply_returns_empty_content() -> None:
    deltas, chat, voice = parse([])
    assert deltas == []
    assert chat == ""
    assert voice == ""


def test_captures_versioned_parts_while_streaming_chat_and_voice() -> None:
    text = (
        "```jsonc\n"
        "{\n"
        '  "version": 1,\n'
        '  "chat": "서버 상태예요",\n'
        '  "voice": "서버 상태예요",\n'
        '  "parts": [\n'
        '    {"type": "text", "text": "서버 상태예요"},\n'
        '    {"type": "widget", "mode": "template", "widget_id": "card",\n'
        '     "data": {"state": "ok", "note": "a\\"b"}},\n'
        "  ],\n"
        "}\n"
        "```"
    )
    parser = ReplyStreamParser()
    deltas: list[ReplyDelta] = []
    for chunk in list(text):
        deltas.extend(parser.feed(chunk))
    finish = parser.finish()
    deltas.extend(finish.deltas)
    assert finish.content.chat == "서버 상태예요"
    assert finish.content.voice == "서버 상태예요"
    assert finish.content.version == 1
    assert finish.content.parts_error is False
    assert finish.content.parts == [
        {"type": "text", "text": "서버 상태예요"},
        {
            "type": "widget",
            "mode": "template",
            "widget_id": "card",
            "data": {"state": "ok", "note": 'a"b'},
        },
    ]
    assert joined(deltas, "chat") == "서버 상태예요"


def test_derives_chat_from_text_parts_when_chat_field_missing() -> None:
    text = '{"version":1,"parts":[{"type":"text","text":"안녕"},{"type":"text","text":"하세요"}]}'
    deltas, chat, voice = parse(list(text))
    assert chat == "안녕하세요"
    assert voice == "안녕하세요"
    assert joined(deltas, "chat") == "안녕하세요"
    assert joined(deltas, "voice") == "안녕하세요"


def test_invalid_parts_jsonc_marks_parts_error_and_falls_back_to_chat() -> None:
    text = '{"chat":"본문","voice":"본문","parts":[{"type": "text" "text": "broken"}]}'
    parser = ReplyStreamParser()
    deltas = parser.feed(text)
    finish = parser.finish()
    deltas.extend(finish.deltas)
    assert finish.content.chat == "본문"
    assert finish.content.voice == "본문"
    assert finish.content.parts_error is True
    assert finish.content.parts is None
    assert joined(deltas, "chat") == "본문"


def test_parts_template_comment_markers_inside_strings_are_preserved() -> None:
    payload = {
        "version": 1,
        "chat": "카드",
        "voice": "카드",
        "parts": [
            {
                "type": "widget",
                "mode": "generated",
                "template": '<a href="https://example.com">x</a>/* note */',
                "data": {},
            }
        ],
    }
    text = json.dumps(payload, ensure_ascii=False)
    for chunks in ([text], list(text)):
        parser = ReplyStreamParser()
        deltas: list[ReplyDelta] = []
        for chunk in chunks:
            deltas.extend(parser.feed(chunk))
        finish = parser.finish()
        deltas.extend(finish.deltas)
        assert finish.content.parts_error is False
        assert finish.content.parts == payload["parts"]
        assert joined(deltas, "chat") == "카드"


def test_skipped_container_comment_markers_inside_strings_do_not_hide_parts() -> None:
    payload = {
        "version": 1,
        "chat": "카드",
        "voice": "카드",
        "extra": {"url": "https://example.com/a/*b*/"},
        "parts": [{"type": "text", "text": "카드"}],
    }
    text = json.dumps(payload, ensure_ascii=False)
    parser = ReplyStreamParser()
    deltas: list[ReplyDelta] = []
    for chunk in list(text):
        deltas.extend(parser.feed(chunk))
    finish = parser.finish()
    deltas.extend(finish.deltas)
    assert finish.content.parts_error is False
    assert finish.content.parts == payload["parts"]
    assert joined(deltas, "chat") == "카드"


def test_diagnostics_json_ok_reports_structure_without_raw_text() -> None:
    chat = "진단 테스트 채팅 원문 502"
    voice = "진단 테스트 음성 원문 502"
    part_text = "진단 테스트 파트 원문 502"
    widget_note = "진단 테스트 위젯 원문 502"
    payload = {
        "version": 1,
        "chat": chat,
        "voice": voice,
        "parts": [
            {"type": "text", "text": part_text},
            {
                "type": "widget",
                "mode": "template",
                "widget_id": "card",
                "data": {"note": widget_note},
            },
        ],
        "widget": [{"legacy": widget_note}],
    }
    text = json.dumps(payload, ensure_ascii=False)
    deltas, parsed_chat, parsed_voice, diagnostics = parse_with_diagnostics([text])
    assert parsed_chat == chat
    assert parsed_voice == voice
    assert joined(deltas, "chat") == chat
    assert diagnostics.version == 1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(chat)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(voice)
    assert diagnostics.chat_voice_mirrored is False
    assert diagnostics.parts_count == 2
    assert diagnostics.parts_type_counts == {"text": 1, "widget": 1}
    assert diagnostics.parts_valid is True
    assert diagnostics.legacy_widget_present is True
    assert diagnostics.legacy_widget_ignored is True
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.JSON_OK
    fields = diagnostics.to_log_fields()
    assert fields["recovery_path"] == "json_ok"
    assert fields["parts_type_counts"] == {"text": 1, "widget": 1}
    assert_no_raw_text(diagnostics, chat, voice, part_text, widget_note)
    fields["parts_type_counts"]["text"] = 99
    assert diagnostics.parts_type_counts == {"text": 1, "widget": 1}

    _, _, _, char_diagnostics = parse_with_diagnostics(list(text))
    assert char_diagnostics == diagnostics


def test_diagnostics_plain_text_fallback() -> None:
    raw = "도구 실행 결과 평문 502"
    deltas, chat, voice, diagnostics = parse_with_diagnostics(
        ["도구 실행 ", "결과 평문 502"]
    )
    assert chat == voice == raw
    assert joined(deltas, "chat") == raw
    assert diagnostics.version == -1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(raw)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(raw)
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.legacy_widget_present is False
    assert diagnostics.legacy_widget_ignored is False
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "plain"
    assert diagnostics.recovery_path is ReplyRecoveryPath.PLAIN_TEXT_FALLBACK
    assert_no_raw_text(diagnostics, raw, "도구 실행 ")


def test_diagnostics_parts_text_derived() -> None:
    text = (
        '{"version":1,"parts":[{"type":"text","text":"파트 유도 원문 502"},'
        '{"type":"text","text":" 이어붙임"}]}'
    )
    deltas, chat, voice, diagnostics = parse_with_diagnostics(list(text))
    expected = "파트 유도 원문 502 이어붙임"
    assert chat == voice == expected
    assert joined(deltas, "chat") == expected
    assert diagnostics.version == 1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(expected)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(expected)
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.parts_count == 2
    assert diagnostics.parts_type_counts == {"text": 2}
    assert diagnostics.parts_valid is True
    assert diagnostics.legacy_widget_present is False
    assert diagnostics.legacy_widget_ignored is False
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.PARTS_TEXT_DERIVED
    assert_no_raw_text(diagnostics, "파트 유도 원문 502", " 이어붙임")


def test_diagnostics_parts_error_text_fallback() -> None:
    raw = '{"version":1,"parts":[{"type":"text" "text":"깨진 파트 원문 502"}]}'
    deltas, chat, voice, diagnostics = parse_with_diagnostics([raw])
    assert chat == voice == raw
    assert joined(deltas, "chat") == raw
    assert diagnostics.version == 1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(raw)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(raw)
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.legacy_widget_present is False
    assert diagnostics.legacy_widget_ignored is False
    assert diagnostics.parts_error is True
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.PARTS_ERROR_TEXT_FALLBACK
    assert_no_raw_text(diagnostics, raw, "깨진 파트 원문 502")


def test_diagnostics_parts_error_with_chat_preserves_existing_path() -> None:
    text = '{"chat":"본문 502","voice":"본문 502","parts":[{"type": "text" "text": "broken"}]}'
    _, chat, voice, diagnostics = parse_with_diagnostics([text])
    assert chat == voice == "본문 502"
    assert diagnostics.version == -1
    assert diagnostics.chat_present is True
    assert diagnostics.voice_present is True
    assert diagnostics.chat_voice_mirrored is False
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.parts_error is True
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.JSON_OK
    assert_no_raw_text(diagnostics, "본문 502", "broken")


def test_diagnostics_chat_only_mirrors_voice() -> None:
    text = '{"version":1,"chat":"채팅만 있는 원문 502"}'
    deltas, chat, voice, diagnostics = parse_with_diagnostics([text])
    expected = "채팅만 있는 원문 502"
    assert chat == voice == expected
    assert joined(deltas, "voice") == expected
    assert diagnostics.version == 1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(expected)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(expected)
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.CHAT_VOICE_MIRRORED
    assert_no_raw_text(diagnostics, expected)


def test_diagnostics_voice_only_mirrors_chat() -> None:
    text = '{"voice":"음성만 있는 원문 502"}'
    deltas, chat, voice, diagnostics = parse_with_diagnostics([text])
    expected = "음성만 있는 원문 502"
    assert chat == voice == expected
    assert joined(deltas, "chat") == expected
    assert diagnostics.version == -1
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.CHAT_VOICE_MIRRORED
    assert_no_raw_text(diagnostics, expected)


def test_diagnostics_empty_reply_fallback() -> None:
    deltas, chat, voice, diagnostics = parse_with_diagnostics([])
    assert deltas == []
    assert chat == voice == ""
    assert diagnostics.version == -1
    assert diagnostics.chat_present is False
    assert diagnostics.chat_length == 0
    assert diagnostics.voice_present is False
    assert diagnostics.voice_length == 0
    assert diagnostics.chat_voice_mirrored is False
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.legacy_widget_present is False
    assert diagnostics.legacy_widget_ignored is False
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "detect"
    assert diagnostics.recovery_path is ReplyRecoveryPath.EMPTY_REPLY_FALLBACK
    assert_no_raw_text(diagnostics)


def test_diagnostics_whitespace_only_reply_is_empty_detect_fallback() -> None:
    _, chat, voice, diagnostics = parse_with_diagnostics(["   \n"])
    assert chat == voice == ""
    assert diagnostics.chat_present is False
    assert diagnostics.voice_present is False
    assert diagnostics.chat_voice_mirrored is False
    assert diagnostics.mode == "detect"
    assert diagnostics.recovery_path is ReplyRecoveryPath.EMPTY_REPLY_FALLBACK
    assert_no_raw_text(diagnostics, "   \n")


def test_diagnostics_json_without_chat_fields_uses_raw_text_fallback() -> None:
    raw = '{"tool":"lookup","arguments":{"id":1}}'
    deltas, chat, voice, diagnostics = parse_with_diagnostics([raw])
    assert chat == voice == raw
    assert joined(deltas, "chat") == raw
    assert diagnostics.version == -1
    assert diagnostics.chat_present is True
    assert diagnostics.chat_length == len(raw)
    assert diagnostics.voice_present is True
    assert diagnostics.voice_length == len(raw)
    assert diagnostics.chat_voice_mirrored is True
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_type_counts == {}
    assert diagnostics.parts_valid is False
    assert diagnostics.legacy_widget_present is False
    assert diagnostics.legacy_widget_ignored is False
    assert diagnostics.parts_error is False
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.JSON_RAW_TEXT_FALLBACK
    assert_no_raw_text(diagnostics, raw, "lookup")


def test_diagnostics_legacy_widget_primitive_is_present_and_ignored() -> None:
    text = '{"chat":"레거시 위젯 원문 502","widget": null}'
    _, chat, voice, diagnostics = parse_with_diagnostics([text])
    assert chat == voice == "레거시 위젯 원문 502"
    assert diagnostics.legacy_widget_present is True
    assert diagnostics.legacy_widget_ignored is True
    assert diagnostics.parts_count == 0
    assert diagnostics.parts_valid is False
    assert diagnostics.mode == "json"
    assert diagnostics.recovery_path is ReplyRecoveryPath.CHAT_VOICE_MIRRORED
    assert_no_raw_text(diagnostics, "레거시 위젯 원문 502")


def test_diagnostics_parts_type_distribution_handles_unknown_items() -> None:
    text = (
        '{"chat":"타입 분포 502","voice":"타입 분포 502","parts":['
        '{"type":"text","text":"타입 분포 502"},'
        '{"type":"custom"},'
        '{"no_type":true},'
        '"raw",'
        '{"type":123}]}'
    )
    _, chat, voice, diagnostics = parse_with_diagnostics([text])
    assert chat == voice == "타입 분포 502"
    assert diagnostics.parts_count == 5
    assert diagnostics.parts_type_counts == {
        "text": 1,
        "unknown": 4,
    }
    assert diagnostics.parts_valid is False
    assert diagnostics.parts_error is False
    assert diagnostics.recovery_path is ReplyRecoveryPath.JSON_OK
    assert_no_raw_text(diagnostics, "타입 분포 502", '"raw"', "custom")


def test_diagnostics_unknown_part_type_is_bucketed_and_not_logged() -> None:
    secret = "SYNTHETIC_SECRET_TOKEN_XYZ"
    payload = {
        "chat": "비밀 타입 원문 502",
        "voice": "비밀 타입 원문 502",
        "parts": [{"type": secret, "payload": secret}],
    }
    text = json.dumps(payload, ensure_ascii=False)
    _, chat, voice, diagnostics = parse_with_diagnostics([text])
    assert chat == voice == "비밀 타입 원문 502"
    assert diagnostics.parts_count == 1
    assert diagnostics.parts_type_counts == {"unknown": 1}
    assert diagnostics.parts_valid is False
    assert diagnostics.parts_error is False
    assert diagnostics.recovery_path is ReplyRecoveryPath.JSON_OK
    assert secret not in json.dumps(diagnostics.to_log_fields(), ensure_ascii=False)
    assert secret not in repr(diagnostics)
    assert_no_raw_text(diagnostics, "비밀 타입 원문 502", secret)


def test_diagnostics_version_fallback_matches_existing_version_rules() -> None:
    parser = ReplyStreamParser()
    parser.feed('{"chat":"버전 없음 502","voice":"버전 없음 502"}')
    finish = parser.finish()
    assert finish.content.version is None
    assert finish.diagnostics.version == -1

    parser = ReplyStreamParser()
    parser.feed(
        '{"version": broken, "chat":"버전 오류 502","voice":"버전 오류 502"}'
    )
    finish = parser.finish()
    assert finish.content.version == -1
    assert finish.diagnostics.version == -1

    parser = ReplyStreamParser()
    parser.feed('{"version":2,"chat":"버전 이 502","voice":"버전 이 502"}')
    finish = parser.finish()
    assert finish.content.version == 2
    assert finish.diagnostics.version == 2
    assert_no_raw_text(finish.diagnostics, "버전 이 502")


def test_reply_parse_finished_emits_structured_diagnostics_without_raw_text() -> None:
    chat = "운영 로그 원문 채팅 508"
    voice = "운영 로그 원문 음성 508"
    part_text = "운영 로그 원문 파트 508"
    widget_note = "운영 로그 원문 위젯 508"
    prompt_like = "SYSTEM_PROMPT_SECRET_508"
    payload = {
        "version": 1,
        "chat": chat,
        "voice": voice,
        "parts": [
            {"type": "text", "text": part_text},
            {
                "type": "widget",
                "mode": "template",
                "widget_id": "card",
                "data": {"note": widget_note},
            },
        ],
        "widget": [{"legacy": widget_note}],
        "system_prompt": prompt_like,
    }
    text = json.dumps(payload, ensure_ascii=False)
    capture = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[capture])
    )

    _, parsed_chat, parsed_voice, diagnostics = parse_with_diagnostics([text])

    assert parsed_chat == chat
    assert parsed_voice == voice
    events = capture.find(event="reply.parse.finished")
    assert len(events) == 1
    event = events[0]
    assert event.component == "reply_format"
    assert event.level == LogLevel.INFO
    assert event.outcome == "ok"
    assert event.reason == "json_ok"
    assert event.fields == diagnostics.to_log_fields()
    assert set(event.fields) == EXPECTED_LOG_FIELDS
    assert event.fields["version"] == 1
    assert event.fields["parts_type_counts"] == {"text": 1, "widget": 1}
    assert event.fields["legacy_widget_present"] is True
    assert event.fields["legacy_widget_ignored"] is True

    serialized = json.dumps(event.to_dict(), ensure_ascii=False)
    output = stream.getvalue()
    for raw in (text, chat, voice, part_text, widget_note, prompt_like):
        assert raw not in serialized
        assert raw not in output


def test_reply_parse_finished_warns_for_parts_error_or_version_fallback() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )

    broken_parts = (
        '{"chat":"파싱 경고 본문 508","voice":"파싱 경고 본문 508",'
        '"parts":[{"type": "text" "text": "broken"}]}'
    )
    parse_with_diagnostics([broken_parts])
    parts_error_event = capture.find(event="reply.parse.finished")[-1]
    assert parts_error_event.level == LogLevel.WARNING
    assert parts_error_event.outcome == "ok"
    assert parts_error_event.reason == "json_ok"
    assert parts_error_event.fields["parts_error"] is True
    assert parts_error_event.fields["version"] == -1

    parse_with_diagnostics(["평문 폴백 508"])
    fallback_event = capture.find(event="reply.parse.finished")[-1]
    assert fallback_event.level == LogLevel.WARNING
    assert fallback_event.outcome == "fallback"
    assert fallback_event.reason == "plain_text_fallback"
    assert fallback_event.fields["version"] == -1

    parse_with_diagnostics(['{"version":1,"chat":"미러링 508"}'])
    mirrored_event = capture.find(event="reply.parse.finished")[-1]
    assert mirrored_event.level == LogLevel.INFO
    assert mirrored_event.outcome == "fallback"
    assert mirrored_event.reason == "chat_voice_mirrored"
    assert mirrored_event.fields["version"] == 1


def test_log_raw_model_jsonc_false_never_emits_raw_content() -> None:
    chat = "원문 비공개 채팅 508"
    text = json.dumps(
        {"version": 1, "chat": chat, "voice": chat},
        ensure_ascii=False,
    )
    sink_calls: list[tuple[str, str | None]] = []
    keys: set[str] = set()
    capture = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[capture])
    )

    parser = ReplyStreamParser(
        lambda raw, dedup_key: sink_calls.append((raw, dedup_key)),
        log_raw_model_jsonc=False,
        already_captured_dedup_keys=keys,
    )
    parser.feed(text)
    finish = parser.finish()

    assert finish.content.chat == chat
    assert sink_calls == []
    assert keys == set()
    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False)
        for event in capture.events
    )
    output = stream.getvalue()
    for raw in (text, chat):
        assert raw not in serialized
        assert raw not in output


def test_log_raw_model_jsonc_true_sends_raw_only_to_callback_and_dedups() -> None:
    secret = "원문 JSONC 전용 채팅 508"
    text = json.dumps(
        {"version": 1, "chat": secret, "voice": secret},
        ensure_ascii=False,
    )
    capture = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[capture])
    )

    with isolated_trace_context(
        make_trace(
            trace_id="trace-508",
            turn_id="turn-508",
            attempt=2,
        )
    ):
        expected_key = raw_jsonc_dedup_key()
        assert expected_key is not None
        assert "trace_id=trace-508" in expected_key
        assert "turn_id=turn-508" in expected_key
        assert "attempt=2" in expected_key

        keys: set[str] = set()
        captured: list[tuple[str, str | None]] = []
        parser = ReplyStreamParser(
            lambda raw, dedup_key: captured.append((raw, dedup_key)),
            log_raw_model_jsonc=True,
            already_captured_dedup_keys=keys,
        )
        parser.feed(text)
        finish = parser.finish()

        assert finish.content.chat == secret
        assert captured == [(text, expected_key)]
        assert keys == {expected_key}

        duplicate: list[tuple[str, str | None]] = []
        second = ReplyStreamParser(
            lambda raw, dedup_key: duplicate.append((raw, dedup_key)),
            log_raw_model_jsonc=True,
            already_captured_dedup_keys=keys,
        )
        second.feed(text)
        second.finish()
        assert duplicate == []

    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False)
        for event in capture.events
    )
    output = stream.getvalue()
    for raw in (text, secret):
        assert raw not in serialized
        assert raw not in output


def test_finish_accepts_raw_jsonc_capture_overrides() -> None:
    secret = "종료 인자 원문 508"
    text = json.dumps(
        {"version": 1, "chat": secret, "voice": secret},
        ensure_ascii=False,
    )
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    captured: list[tuple[str, str | None]] = []
    parser = ReplyStreamParser()
    parser.feed(text)
    parser.finish(
        raw_jsonc_sink=lambda raw, dedup_key: captured.append((raw, dedup_key)),
        log_raw_model_jsonc=True,
    )
    assert captured == [(text, raw_jsonc_dedup_key())]


def test_raw_jsonc_sink_failure_does_not_break_parse_or_leak_raw_text() -> None:
    secret = "실패 격리 원문 508"
    text = json.dumps(
        {"version": 1, "chat": secret, "voice": secret},
        ensure_ascii=False,
    )
    capture = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[capture])
    )

    def failing_sink(raw: str, dedup_key: str | None) -> None:
        raise RuntimeError("synthetic content sink failure")

    parser = ReplyStreamParser(failing_sink, log_raw_model_jsonc=True)
    parser.feed(text)
    finish = parser.finish()

    assert finish.content.chat == secret
    failed = capture.find(event="reply.parse.raw_jsonc_capture_failed")
    assert len(failed) == 1
    assert failed[0].level == LogLevel.WARNING
    assert failed[0].outcome == "failed"
    assert failed[0].reason == "logging_sink_failed"
    serialized = json.dumps(failed[0].to_dict(), ensure_ascii=False)
    output = stream.getvalue()
    for raw in (text, secret):
        assert raw not in serialized
        assert raw not in output
