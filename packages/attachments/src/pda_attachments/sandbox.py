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


def _worker_command() -> list[str]:
    return [sys.executable, "-m", "pda_attachments.worker"]


def _spawn_worker() -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        _worker_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_worker_environment(),
    )


def _terminate(process: subprocess.Popen[bytes]) -> None:
    try:
        process.kill()
    except OSError:
        pass


def _communicate_worker(
    process: subprocess.Popen[bytes], payload: bytes, timeout: float
) -> tuple[int, bytes]:
    """Communicate with the parser worker outside the event loop.

    Uvicorn uses SelectorEventLoop on Windows when reload or multiple workers
    are enabled, and that loop cannot create asyncio subprocesses. Communicating
    in a worker thread works with every event loop while keeping the process
    handle available to terminate it when the caller is cancelled.
    """
    try:
        stdout, _stderr = process.communicate(payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate(process)
        try:
            process.communicate()
        except OSError, ValueError:
            pass
        raise AttachmentError("parse_timeout") from None
    except OSError:
        _terminate(process)
        raise AttachmentError("parse_failed") from None
    if process.returncode is None:
        raise AttachmentError("parse_failed")
    return process.returncode, stdout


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
        process = _spawn_worker()
    except OSError:
        raise AttachmentError("parse_failed") from None
    try:
        future = asyncio.get_running_loop().run_in_executor(
            None, _communicate_worker, process, payload, limits.parse_timeout_seconds
        )
    except BaseException:
        _terminate(process)
        raise
    try:
        returncode, stdout = await asyncio.shield(future)
    except asyncio.CancelledError:
        _terminate(process)
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                _terminate(process)
            except AttachmentError:
                break
        if future.done() and not future.cancelled():
            future.exception()
        raise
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
