"""Isolated parser execution: one short-lived subprocess per attachment."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from contextlib import suppress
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
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pda_attachments.worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_worker_environment(),
        )
    except OSError:
        raise AttachmentError("parse_failed") from None
    try:
        stdout, _stderr = await asyncio.wait_for(
            process.communicate(payload), timeout=limits.parse_timeout_seconds
        )
    except TimeoutError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise AttachmentError("parse_timeout") from None
    if process.returncode != 0:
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
