"""Character aggregate: components belong to one stable character, never a filename."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

type ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
type ModelId = Literal["hanaka-haru", "iruka"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CharacterCreate(StrictModel):
    name: ShortText
    model_id: ModelId
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ] = "concise and kind"
    provider_id: UUID | None = None
    voice: ShortText | None = None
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


class VoiceConfiguration(StrictModel):
    character_id: UUID
    provider_id: UUID | None = None
    voice: ShortText | None = None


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
