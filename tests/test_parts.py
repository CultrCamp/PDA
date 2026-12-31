"""Versioned content parts validation and text fallback (ADR-015)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pda_persistence import parts as parts_module
from pda_persistence.parts import (
    TextPart,
    WidgetPart,
    WidgetSpecPart,
    text_only_reply,
    validate_reply_parts,
)


def test_accepts_text_and_all_three_widget_modes() -> None:
    parts = validate_reply_parts(
        "확인했어요",
        [
            {"type": "text", "text": "확인했어요"},
            {
                "type": "widget",
                "mode": "template",
                "widget_id": "card",
                "data": {"a": 1},
            },
            {
                "type": "widget",
                "mode": "guideline",
                "widget_id": "guide",
                "source": {"blocks": [{"type": "text", "text": "ok"}]},
                "data": {},
            },
            {
                "type": "widget",
                "mode": "generated",
                "template": "<p>{{ x }}</p>",
                "data": {"x": "hi"},
                "placement": "screen",
            },
        ],
        version=1,
    )
    assert isinstance(parts[0], TextPart)
    widgets = [p for p in parts[1:] if isinstance(p, WidgetSpecPart)]
    assert [p.mode for p in widgets] == ["template", "guideline", "generated"]
    assert "placement" not in widgets[2].model_dump()
    assert "Placement" not in parts_module.__all__


def test_legacy_placement_is_ignored_for_widget_spec_and_widget_part() -> None:
    parts = validate_reply_parts(
        "요약",
        [
            {
                "type": "widget",
                "mode": "generated",
                "template": "<p>x</p>",
                "placement": "screen",
            }
        ],
        version=1,
    )
    assert isinstance(parts[1], WidgetSpecPart)
    assert "placement" not in parts[1].model_dump()

    widget_part = WidgetPart.model_validate(
        {
            "type": "widget",
            "widget_id": "card",
            "mode": "template",
            "placement": "inline",
            "html": "<p>x</p>",
            "template_hash": "a" * 64,
        }
    )
    assert "placement" not in widget_part.model_dump()


def test_unknown_extra_fields_still_fall_back_to_text() -> None:
    assert validate_reply_parts(
        "설명",
        [
            {
                "type": "widget",
                "mode": "generated",
                "template": "<p>x</p>",
                "extra": True,
            }
        ],
        version=1,
    ) == text_only_reply("설명")
    with pytest.raises(ValidationError):
        WidgetPart.model_validate(
            {
                "type": "widget",
                "widget_id": "card",
                "mode": "template",
                "placement": "inline",
                "extra": True,
                "html": "<p>x</p>",
                "template_hash": "a" * 64,
            }
        )


def test_missing_parts_falls_back_to_text() -> None:
    assert validate_reply_parts("안녕", None) == text_only_reply("안녕")
    assert validate_reply_parts("안녕", [], version=1) == text_only_reply("안녕")


def test_unsupported_version_or_non_list_falls_back_to_text() -> None:
    assert validate_reply_parts(
        "안녕", [{"type": "text", "text": "안녕"}], version=2
    ) == text_only_reply("안녕")
    assert validate_reply_parts(
        "안녕", [{"type": "text", "text": "안녕"}], version=1.0
    ) == text_only_reply("안녕")
    assert validate_reply_parts("안녕", "not-a-list", version=1) == text_only_reply(
        "안녕"
    )
    assert validate_reply_parts(
        "안녕", [{"type": "text", "text": "안녕"}] * 17, version=1
    ) == text_only_reply("안녕")


def test_invalid_widget_part_falls_back_to_text_only() -> None:
    parts = validate_reply_parts(
        "설명",
        [
            {"type": "text", "text": "설명"},
            {"type": "widget", "mode": "template", "data": {}},
        ],
        version=1,
    )
    assert parts == text_only_reply("설명")


def test_unsupported_part_degrades_to_its_text_field_or_is_dropped() -> None:
    parts = validate_reply_parts(
        "본문 (출처)",
        [
            {"type": "text", "text": "본문"},
            {"type": "image", "url": "https://example.invalid/a.png"},
            {"type": "citation", "text": " (출처)"},
        ],
        version=1,
    )
    assert "".join(p.text for p in parts if isinstance(p, TextPart)) == "본문 (출처)"
    assert len(parts) == 2


def test_text_part_mismatch_with_chat_falls_back_to_text() -> None:
    parts = validate_reply_parts(
        "화면 본문",
        [
            {"type": "text", "text": "다른 본문"},
            {"type": "widget", "mode": "generated", "template": "<p>x</p>"},
        ],
        version=1,
    )
    assert parts == text_only_reply("화면 본문")


def test_widget_only_parts_prepend_chat_text() -> None:
    parts = validate_reply_parts(
        "요약",
        [{"type": "widget", "mode": "generated", "template": "<p>x</p>"}],
        version=1,
    )
    assert parts[0] == TextPart(text="요약")
    assert isinstance(parts[1], WidgetSpecPart)


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "widget", "mode": "template"},
        {
            "type": "widget",
            "mode": "template",
            "widget_id": "card",
            "template": "<p>x</p>",
        },
        {"type": "widget", "mode": "guideline", "widget_id": "guide"},
        {"type": "widget", "mode": "generated"},
        {"type": "widget", "mode": "generated", "template": "  "},
        {"type": "widget", "mode": "generated", "template": "<p>x</p>", "source": {}},
    ],
)
def test_widget_spec_part_rejects_invalid_mode_payload(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        WidgetSpecPart.model_validate(payload)
