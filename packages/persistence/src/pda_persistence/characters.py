"""Character aggregate: components belong to one stable character, never a filename."""

from collections.abc import Mapping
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
type ModelId = Literal["hanaka-haru", "iruka"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CharacterConflict(ChatConflict):
    """A character mutation or explicit legacy mapping conflicts with stored state."""


class CharacterCreate(StrictModel):
    name: ShortText
    model_id: ModelId
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ] = "concise and kind"
    system_prompt: Annotated[str, Field(max_length=16000)] = ""
    provider_id: UUID | None = None
    voice: VoiceText | None = None
    style: VoiceText | None = None
    legacy_persona_id: UUID | None = None


class Live2DBinding(StrictModel):
    character_id: UUID
    model_id: ModelId
    rig_path: Annotated[
        str, StringConstraints(pattern=r"^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$")
    ]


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
    rig_path: Annotated[
        str, StringConstraints(pattern=r"^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$")
    ]


class PersonalityUpdate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    system_prompt: Annotated[str, Field(max_length=16000)]


class VoiceUpdate(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]
    provider_id: UUID | None = None
    voice: VoiceText | None = None
    style: VoiceText | None = None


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
        },
    )
