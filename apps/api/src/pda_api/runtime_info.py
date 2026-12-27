"""Runtime build info exposed to the web shell for the debug banner."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict

_GIT_HASH_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_GIT_HASH_LENGTH = 6
_REPO_ROOT = Path(__file__).resolve().parents[4]


class RuntimeInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    debug: bool = False
    git_hash: str | None = None


def resolve_git_hash(root: Path) -> str | None:
    """Return the first six hex characters of the checkout's HEAD commit."""
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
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
    value = completed.stdout.strip().lower()
    if _GIT_HASH_PATTERN.fullmatch(value) is None:
        return None
    return value[:_GIT_HASH_LENGTH]


def configure_runtime_info(app: FastAPI, *, debug: bool) -> None:
    app.state.runtime_debug = debug


def install_runtime_info(app: FastAPI) -> None:
    configure_runtime_info(app, debug=False)

    @app.get("/api/v1/runtime", response_model=RuntimeInfo)
    async def runtime(request: Request) -> RuntimeInfo:
        debug = getattr(request.app.state, "runtime_debug", False) is True
        if not debug:
            return RuntimeInfo()
        return RuntimeInfo(debug=True, git_hash=resolve_git_hash(_REPO_ROOT))
