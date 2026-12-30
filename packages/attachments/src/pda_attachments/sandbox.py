"""Isolated parser execution: one short-lived subprocess per attachment."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from pda_attachments.model import (
    DEFAULT_LIMITS,
    AttachmentError,
    AttachmentLimits,
    ParsedAttachment,
)

_SRC_ROOT = str(Path(__file__).resolve().parents[1])


def _worker_environment() -> dict[str, str]:
    """Minimal environment: the parser process never inherits server secrets."""
    env = {
        "PYTHONPATH": _SRC_ROOT,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    for name in ("SYSTEMROOT", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def _run_worker(payload: bytes, timeout: float) -> tuple[int, bytes]:
    """Run the parser worker outside the event loop.

    Uvicorn uses SelectorEventLoop on Windows when reload or multiple workers
    are enabled, and that loop cannot create asyncio subprocesses. Running
    subprocess.run in a worker thread works with every event loop.
    """
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pda_attachments.worker"],
            input=payload,
            capture_output=True,
            env=_worker_environment(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AttachmentError("parse_timeout") from None
    except OSError:
        raise AttachmentError("parse_failed") from None
    return completed.returncode, completed.stdout


async def parse_in_sandbox(
    data: bytes,
    filename: str,
    declared_mime: str,
    limits: AttachmentLimits = DEFAULT_LIMITS,
) -> ParsedAttachment:
    """Validate and extract an attachment in a separate process with a timeout."""
    if len(data) > limits.max_bytes:
        raise AttachmentError("too_large", status=413)
    payload = json.dumps(
        {
            "filename": filename,
            "declared_mime": declared_mime,
            "data": base64.b64encode(data).decode("ascii"),
            "limits": asdict(limits),
        }
    ).encode("utf-8")
    returncode, stdout = await asyncio.to_thread(
        _run_worker, payload, limits.parse_timeout_seconds
    )
    if returncode != 0:
        raise AttachmentError("parse_failed")
    try:
        response = json.loads(stdout)
    except ValueError:
        raise AttachmentError("parse_failed") from None
    if not isinstance(response, dict):
        raise AttachmentError("parse_failed")
    if response.get("ok") is True:
        try:
            return ParsedAttachment.model_validate(response.get("result"))
        except ValueError:
            raise AttachmentError("parse_failed") from None
    error = response.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        status = error.get("status")
        if isinstance(code, str) and code:
            raise AttachmentError(
                code, status=status if isinstance(status, int) else 422
            )
    raise AttachmentError("parse_failed")
