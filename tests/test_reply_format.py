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
