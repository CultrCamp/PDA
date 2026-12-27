"""Versioned structured content parts for chat replies (ADR-015, FR-06/13)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pda_mcp.model import WidgetId

CONTENT_PARTS_VERSION = 1
MAX_PARTS_PER_MESSAGE = 16

type RenderMode = Literal["template", "guideline", "generated"]


def _strip_legacy_placement(data: object) -> object:
    if isinstance(data, dict) and "placement" in data:
        cleaned = dict(data)
        cleaned.pop("placement")
        return cleaned
    return data


class PartModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TextPart(PartModel):
    type: Literal["text"] = "text"
    text: str


class WidgetSpecPart(PartModel):
    """Model-requested widget before server rendering (untrusted input)."""

    type: Literal["widget"] = "widget"
    mode: RenderMode = "template"
    widget_id: WidgetId | None = None
    template: str | None = Field(default=None, max_length=65536)
    source: dict[str, object] | None = None
    data: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _ignore_legacy_placement(cls, data: object) -> object:
        return _strip_legacy_placement(data)

    @model_validator(mode="after")
    def _check_mode_payload(self) -> WidgetSpecPart:
        if self.mode == "template":
            if self.widget_id is None:
                raise ValueError("widget_id_required")
            if self.template is not None or self.source is not None:
                raise ValueError("widget_payload_not_allowed")
        elif self.mode == "guideline":
            if self.source is None:
                raise ValueError("widget_source_required")
            if self.template is not None:
                raise ValueError("widget_payload_not_allowed")
        else:
            if self.template is None or not self.template.strip():
                raise ValueError("widget_template_required")
            if self.widget_id is not None or self.source is not None:
                raise ValueError("widget_payload_not_allowed")
        return self


class WidgetPart(PartModel):
    """Rendered, sanitized widget part sent to clients and replayed from history."""

    type: Literal["widget"] = "widget"
    widget_id: str | None = None
    mode: RenderMode
    html: str
    template_hash: str
    widget_version: int = Field(default=1, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _ignore_legacy_placement(cls, data: object) -> object:
        return _strip_legacy_placement(data)


class WidgetRecord(PartModel):
    """Persisted widget artifact: sanitized HTML plus template/guideline JSON and data."""

    part: WidgetPart
    template: str | None = None
    guideline: str | None = None
    source: dict[str, object] | None = None
    data: dict[str, object] = Field(default_factory=dict)


type ReplyPart = TextPart | WidgetSpecPart
type StoredPart = TextPart | WidgetRecord
type MessagePart = TextPart | WidgetPart


def text_only_reply(chat: str) -> tuple[ReplyPart, ...]:
    return (TextPart.model_construct(text=chat),)


def validate_reply_parts(
    chat: str,
    raw_parts: object,
    version: object = None,
) -> tuple[ReplyPart, ...]:
    """Validate versioned content parts; any failure falls back to plain text.

    Unsupported part types degrade to their ``text`` field when present and
    are dropped otherwise. Invalid known parts or a text mismatch discard all
    widgets so the chat text is always preserved.
    """
    if raw_parts is None:
        return text_only_reply(chat)
    if version is not None and (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != CONTENT_PARTS_VERSION
    ):
        return text_only_reply(chat)
    if not isinstance(raw_parts, list) or len(raw_parts) > MAX_PARTS_PER_MESSAGE:
        return text_only_reply(chat)

    parts: list[ReplyPart] = []
    for item in raw_parts:
        if not isinstance(item, dict):
            return text_only_reply(chat)
        part_type = item.get("type")
        try:
            if part_type == "text":
                parts.append(TextPart.model_validate(item))
            elif part_type == "widget":
                parts.append(WidgetSpecPart.model_validate(item))
            else:
                # Unsupported part: keep its textual fallback if one exists.
                fallback = item.get("text")
                if isinstance(fallback, str):
                    parts.append(TextPart(text=fallback))
        except Exception:  # noqa: BLE001 - invalid part degrades to text fallback.
            return text_only_reply(chat)

    text_parts = [part for part in parts if isinstance(part, TextPart)]
    joined = "".join(part.text for part in text_parts)
    if text_parts and joined != chat:
        return text_only_reply(chat)
    if not text_parts:
        if not parts:
            return text_only_reply(chat)
        parts.insert(0, TextPart(text=chat))
    return tuple(parts)


__all__ = [
    "CONTENT_PARTS_VERSION",
    "MAX_PARTS_PER_MESSAGE",
    "MessagePart",
    "PartModel",
    "RenderMode",
    "ReplyPart",
    "StoredPart",
    "TextPart",
    "WidgetPart",
    "WidgetRecord",
    "WidgetSpecPart",
    "text_only_reply",
    "validate_reply_parts",
]
