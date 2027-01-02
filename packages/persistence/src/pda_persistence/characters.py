"""Character aggregate: components belong to one stable character, never a filename."""

import json
from collections.abc import Mapping
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from pda_persistence.chat import ChatConflict

type ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
type VoiceText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
type VoiceStyleDescription = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
type ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
type RigPath = Annotated[
    str,
    StringConstraints(pattern=r"^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$"),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CharacterConflict(ChatConflict):
    """A character mutation or explicit legacy mapping conflicts with stored state."""


class CharacterBundleInvalid(Exception):
    """The target character bundle cannot be activated as stored."""

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        self.message = message
        super().__init__(code)


class CharacterActivate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    expected_epoch: Annotated[int, Field(ge=1)]
    expected_bundle_version: Annotated[int, Field(ge=1)] | None = None


class ActiveCharacterMeta(StrictModel):
    character_id: UUID
    bundle_version: Annotated[int, Field(ge=1)]
    generation_id: UUID
    epoch: Annotated[int, Field(ge=1)]
    version: Annotated[int, Field(ge=1)]
    updated_at: datetime


class ActiveCharacterState(StrictModel):
    character: CharacterBundle
    active: ActiveCharacterMeta


def activation_request_hash(character_id: UUID, body: CharacterActivate) -> bytes:
    """Return the stable 32-byte request digest used for activation idempotency."""
    canonical = json.dumps(
        {
            "character_id": str(character_id),
            **body.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return sha256(canonical).digest()


class CharacterCreate(StrictModel):
    name: ShortText
    model_id: ModelId
    rig_path: RigPath | None = None
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ] = "concise and kind"
    system_prompt: Annotated[str, Field(max_length=16000)] = ""
    provider_id: UUID | None = None
    voice: VoiceText | None = None
    style: VoiceText | None = None
    voice_style_description: VoiceStyleDescription | None = None
    legacy_persona_id: UUID | None = None


class Live2DBinding(StrictModel):
    character_id: UUID
    model_id: ModelId
    rig_path: RigPath


class PersonalityProfile(StrictModel):
    character_id: UUID
    core_version: Literal[1] = 1
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    system_prompt: Annotated[str, Field(max_length=16000)] = ""


class VoiceConfiguration(StrictModel):
    character_id: UUID
    provider_id: UUID | None = None
    voice: VoiceText | None = None
    style: VoiceText | None = None
    voice_style_description: VoiceStyleDescription | None = None


class CharacterBundle(StrictModel):
    id: UUID
    name: ShortText
    version: Annotated[int, Field(ge=1)]
    persona_id: UUID
    live2d: Live2DBinding
    personality: PersonalityProfile
    voice: VoiceConfiguration

    @model_validator(mode="after")
    def same_owner(self) -> Self:
        if any(
            part.character_id != self.id
            for part in (self.live2d, self.personality, self.voice)
        ):
            raise ValueError("component owner must equal character ID")
        return self


class ModelUpdate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    model_id: ModelId
    rig_path: RigPath


class PersonalityUpdate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    system_prompt: Annotated[str, Field(max_length=16000)]
    voice_style_description: VoiceStyleDescription | None = None


class VoiceUpdate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    provider_id: UUID | None = None
    voice: VoiceText | None = None
    style: VoiceText | None = None
    voice_style_description: VoiceStyleDescription | None = None


def bundle_from_row(
    row: Mapping[str, Any], *, system_prompt: str = ""
) -> CharacterBundle:
    character_id = row["id"]
    return CharacterBundle(
        id=character_id,
        name=row["name"],
        version=row["version"],
        persona_id=row["persona_id"],
        live2d={
            "character_id": character_id,
            "model_id": row["model_id"],
            "rig_path": row["rig_path"],
        },
        personality={
            "character_id": character_id,
            "core_version": row["core_version"],
            "tone": row["tone"],
            "system_prompt": system_prompt,
        },
        voice={
            "character_id": character_id,
            "provider_id": row["provider_id"],
            "voice": row["voice"],
            "style": row["voice_style"],
            "voice_style_description": row.get("voice_style_description"),
        },
    )
