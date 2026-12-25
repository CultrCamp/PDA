"""Shared immutable model configuration for the speech domain."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict

RoundedFloat = Annotated[float, AfterValidator(lambda value: round(value, 4))]


class SpeechModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
