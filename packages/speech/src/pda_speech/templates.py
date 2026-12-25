"""Immutable, declarative mapping templates for the speech compiler (CSI-03)."""

from __future__ import annotations

from typing import Literal, cast

from pydantic import Field

from pda_speech.base import SpeechModel
from pda_speech.text import MAX_SPEECH_TEXT_CHARS

TemplateFamily = Literal["basic", "instruction", "preset"]


class MappingTemplate(SpeechModel):
    template_id: str = Field(min_length=1, max_length=128)
    family: TemplateFamily
    version: int = Field(default=1, ge=1)
    uses_instruction: bool = False
    uses_presets: bool = False
    max_text_chars: int = Field(
        default=MAX_SPEECH_TEXT_CHARS, ge=1, le=MAX_SPEECH_TEXT_CHARS
    )


TEMPLATE_BASIC = MappingTemplate(
    template_id="pda.basic.v1",
    family="basic",
    version=1,
)

TEMPLATE_INSTRUCTION = MappingTemplate(
    template_id="pda.instruction.v1",
    family="instruction",
    version=1,
    uses_instruction=True,
)

TEMPLATE_PRESET = MappingTemplate(
    template_id="pda.preset.v1",
    family="preset",
    version=1,
    uses_presets=True,
)

_TEMPLATES: dict[str, MappingTemplate] = {
    "basic": TEMPLATE_BASIC,
    "instruction": TEMPLATE_INSTRUCTION,
    "preset": TEMPLATE_PRESET,
}

_TEMPLATES_BY_ID: dict[str, MappingTemplate] = {
    template.template_id: template for template in _TEMPLATES.values()
}


def template_family(template: MappingTemplate | str) -> TemplateFamily:
    if isinstance(template, MappingTemplate):
        return template.family
    if isinstance(template, str) and template in _TEMPLATES:
        return cast(TemplateFamily, template)
    raise ValueError("unknown mapping template family")


def get_template(family: str) -> MappingTemplate:
    if not isinstance(family, str):
        raise TypeError("template family must be a string")
    template = _TEMPLATES.get(family) or _TEMPLATES_BY_ID.get(family)
    if template is None:
        raise ValueError("unknown mapping template family")
    return template
