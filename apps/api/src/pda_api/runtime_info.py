"""Runtime build info exposed to the web shell for the debug banner."""

import os
import re
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

_GIT_HASH_PATTERN = re.compile(r"[0-9a-f]{6,64}")
_GIT_HASH_LENGTH = 6
_GIT_HASH_ENV = "git_hash"
_REPO_ROOT = Path(__file__).resolve().parents[4]

type Authorize = Callable[[Request], Awaitable[UUID]]


class RuntimeInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    debug: bool = False
    git_hash: str | None = None


def _normalize_git_hash(value: str) -> str | None:
    normalized = value.strip().lower()
    if _GIT_HASH_PATTERN.fullmatch(normalized) is None:
        return None
    return normalized[:_GIT_HASH_LENGTH]


def resolve_git_hash(root: Path) -> str | None:
    """Return the first six hex characters of the build or checkout commit.

    The image records the short commit hash in the ``git_hash`` environment
    variable at build time. Without it (for example in a local checkout), the
    current short HEAD hash is resolved from git.
    """
    env_hash = os.environ.get(_GIT_HASH_ENV)
    if env_hash is not None and env_hash.strip():
        return _normalize_git_hash(env_hash)
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    if completed.returncode != 0:
        return None
    return _normalize_git_hash(completed.stdout)


def configure_runtime_info(app: FastAPI, *, debug: bool) -> None:
    """Store the debug flag and resolve the build hash once during startup."""
    app.state.runtime_debug = debug
    app.state.runtime_git_hash = resolve_git_hash(_REPO_ROOT) if debug else None


def install_runtime_info(app: FastAPI, owner: Authorize | None = None) -> None:
    """Register the runtime endpoint behind the owner authentication dependency."""

    async def deny(_request: Request) -> UUID:
        raise HTTPException(401)

    authorize = owner if owner is not None else deny
    Owner = Annotated[UUID, Depends(authorize)]
    configure_runtime_info(app, debug=False)

    @app.get("/api/v1/runtime", response_model=RuntimeInfo)
    async def runtime(request: Request, _owner: Owner) -> RuntimeInfo:
        debug = getattr(request.app.state, "runtime_debug", False) is True
        if not debug:
            return RuntimeInfo()
        cached = getattr(request.app.state, "runtime_git_hash", None)
        git_hash = cached if isinstance(cached, str) else None
        return RuntimeInfo(debug=True, git_hash=git_hash)
