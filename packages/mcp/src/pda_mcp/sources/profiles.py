"""Load one trusted source configuration per invocation."""

import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, TypeAdapter

from pda_mcp.model import Identifier

from .config import Target
from .server import SourceServer

type ProfileName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class Profile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    source: str
    resource: Identifier
    target: Target
    enabled: bool = True
    writable: bool = False


def load_server(name: str) -> SourceServer:
    TypeAdapter(ProfileName).validate_python(name)
    root = (Path(sys.prefix) / "etc" / "pda-sources").resolve(strict=True)
    directory = (root / name).resolve(strict=True)
    if directory.parent != root or directory.name != name:
        raise ValueError("invalid_profile")

    def profile_file(path: Path) -> Path:
        if not path.is_absolute():
            path = directory / path
        resolved = path.resolve(strict=True)
        if resolved.parent != directory or not resolved.is_file():
            raise ValueError("file_outside_profile")
        return resolved

    profile = Profile.model_validate_json(
        profile_file(Path("source.json")).read_bytes()
    )
    if profile.target.token is not None:
        raise ValueError("use_separate_token_file")
    secret = directory / "token"
    target = profile.target
    if profile.source == "ssh":
        files = {
            option: str(profile_file(Path(target.options[option])))
            for option in ("identity_file", "known_hosts")
        }
        target = target.model_copy(update={"options": files})
    elif secret.exists():
        target = Target(
            **target.model_dump(),
            token=profile_file(secret).read_text(encoding="utf-8").rstrip("\r\n"),
        )
    return SourceServer(
        source=profile.source,
        resource=profile.resource,
        target=target,
        enabled=profile.enabled,
        writable=profile.writable,
    )
