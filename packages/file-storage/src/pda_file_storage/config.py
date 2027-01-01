"""Install YAML ``file_storage`` configuration (ADR-041)."""

from __future__ import annotations

import unicodedata
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from pda_file_storage.s3_config import S3CompatibleConfig

DEFAULT_ROOT_DIR = "./deploy/.smoke-secrets/files"


class SystemFileIOConfig(BaseModel):
    """System file I/O provider configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    adapter_type: Literal["system_file_io"] = "system_file_io"
    root_dir: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=4096),
    ] = DEFAULT_ROOT_DIR

    @field_validator("root_dir")
    @classmethod
    def _reject_control_characters(cls, value: str) -> str:
        if any(unicodedata.category(char) == "Cc" for char in value):
            raise ValueError("root_dir must not contain control characters")
        return value


FileStorageConfig = Annotated[
    SystemFileIOConfig | S3CompatibleConfig,
    Field(discriminator="adapter_type"),
]


def default_file_storage_config() -> SystemFileIOConfig:
    """Return the default ``system_file_io`` configuration (no I/O)."""
    return SystemFileIOConfig()
