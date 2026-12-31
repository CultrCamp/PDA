"""Subprocess entry point that parses one untrusted attachment."""

from __future__ import annotations

import base64
import json
import sys

from pda_attachments.model import (
    DEFAULT_LIMITS,
    AttachmentError,
    AttachmentLimits,
)
from pda_attachments.parse import parse_attachment


def _apply_resource_limits(limits: AttachmentLimits) -> None:
    try:
        import resource
    except (
        ImportError
    ):  # Windows has no resource module; the parent enforces a timeout.
        return
    setrlimit = getattr(resource, "setrlimit", None)
    if setrlimit is None:
        return

    def apply(resource_limit: object, desired: int) -> None:
        if resource_limit is None:
            return
        getrlimit = getattr(resource, "getrlimit", None)
        if getrlimit is not None:
            try:
                _soft, hard = getrlimit(resource_limit)
            except OSError, ValueError:
                hard = None
            infinity = getattr(resource, "RLIM_INFINITY", None)
            if isinstance(hard, int) and hard >= 0 and hard != infinity:
                desired = min(desired, hard)
        try:
            setrlimit(resource_limit, (desired, desired))
        except OSError, ValueError:
            return

    cpu_seconds = max(1, int(limits.parse_timeout_seconds) + 1)
    apply(getattr(resource, "RLIMIT_CPU", None), cpu_seconds)
    apply(
        getattr(resource, "RLIMIT_AS", None),
        limits.max_parser_memory_bytes,
    )


def handle(payload: dict[str, object]) -> dict[str, object]:
    try:
        filename = payload["filename"]
        declared_mime = payload["declared_mime"]
        raw_data = payload["data"]
        if not isinstance(filename, str) or not isinstance(declared_mime, str):
            raise AttachmentError("parse_failed")
        if not isinstance(raw_data, str):
            raise AttachmentError("parse_failed")
        raw_limits = payload.get("limits")
        limits = (
            AttachmentLimits(**raw_limits)
            if isinstance(raw_limits, dict)
            else DEFAULT_LIMITS
        )
        data = base64.b64decode(raw_data, validate=True)
    except AttachmentError as exc:
        return {"ok": False, "error": {"code": exc.code, "status": exc.status}}
    except Exception:  # noqa: BLE001 - malformed worker input is a parse failure.
        return {"ok": False, "error": {"code": "parse_failed", "status": 422}}
    _apply_resource_limits(limits)
    try:
        parsed = parse_attachment(data, filename, declared_mime, limits)
    except AttachmentError as exc:
        return {"ok": False, "error": {"code": exc.code, "status": exc.status}}
    except Exception:  # noqa: BLE001 - untrusted input; never leak parser errors.
        return {"ok": False, "error": {"code": "parse_failed", "status": 422}}
    return {"ok": True, "result": parsed.model_dump(mode="json")}


def main() -> None:
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("worker input must be an object")
        response = handle(payload)
    except Exception:  # noqa: BLE001 - malformed input never crashes the server.
        response = {"ok": False, "error": {"code": "parse_failed", "status": 422}}
    sys.stdout.buffer.write(json.dumps(response).encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
