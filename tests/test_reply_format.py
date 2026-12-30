import json

from pda_agent_runtime.reply_format import ReplyDelta, ReplyStreamParser


def parse(chunks: list[str]) -> tuple[list[ReplyDelta], str, str]:
    parser = ReplyStreamParser()
    deltas: list[ReplyDelta] = []
    for chunk in chunks:
        deltas.extend(parser.feed(chunk))
    finish = parser.finish()
    deltas.extend(finish.deltas)
    return deltas, finish.content.chat, finish.content.voice


def joined(deltas: list[ReplyDelta], field: str) -> str:
    return "".join(delta.text for delta in deltas if delta.field == field)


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
