"""Allowlist-first redaction and log-injection prevention for PDA logging (LOG-05).

This module is standard-library only and carries no third-party or sibling
``pda_*`` dependencies. It is the privacy layer that runs before structured
events reach a console, JSON, audit, or metrics sink.

Policy notes
------------
* **Allowlist first.** Callers should pass ``allowed_keys`` for each event so
  only explicitly permitted field names survive. Forbidden sensitive keys are
  always stripped, even when a caller mistakenly puts them in ``allowed_keys``.
* **Regex is a safety net, not a guarantee.** Pattern-based redaction of
  URLs, tokens, Base64 blobs, absolute paths, and hashes reduces accidental
  leakage, but it cannot reliably detect every kind of PII or secret. The
  primary control is the allowlist; free-form user, model, tool, and external
  error text must not be logged at all.
* **Safe error codes.** Exceptions are represented by their class name and a
  stable code from :data:`SAFE_ERROR_CODES`. Exception messages and traceback
  text are never copied into log output.
* **Single-line output.** Control characters are neutralized so external
  strings cannot forge additional log lines.
"""

from __future__ import annotations

import asyncio
import builtins
import math
import re
from collections.abc import Collection, Mapping
from typing import Any

__all__ = [
    "FORBIDDEN_FIELD_KEYS",
    "SAFE_ERROR_CODES",
    "SAFE_IDENTIFIER_FIELD_KEYS",
    "classify_exception",
    "enforce_field_length",
    "enforce_line_bytes",
    "filter_allowed_fields",
    "redact_path",
    "redact_sensitive_text",
    "sanitize_control_chars",
    "sanitize_fields",
    "sanitize_traceback_text",
]

PATH_PLACEHOLDER = "<path>"
"""Safe replacement used when an absolute path has no safe basename."""

_MAX_NESTING_DEPTH = 4
_MAX_FIELD_KEY_LENGTH = 128

# Explicit sensitive field names. Matching is normalized (case-insensitive,
# camelCase and separators normalized) and additionally checks segment pairs
# and known suffixes such as ``*_sha256``.
FORBIDDEN_FIELD_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "token",
        "secret",
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "cookies",
        "headers",
        "header",
        "query",
        "query_string",
        "query_params",
        "raw_url",
        "prompt",
        "system_prompt",
        "user_message",
        "assistant_response",
        "audio_base64",
        "image_base64",
        "result_sha256",
        "traceback",
        "exc_text",
        "exc_info",
        "stack_trace",
        "session",
        "session_id",
        "credentials",
        "credential",
        "auth",
        "private_key",
        "access_key",
        "signature",
        "email",
        "dsn",
        "response_body",
        "request_body",
    }
)

# Exact field keys that carry internal auth row identifiers (UUIDs, never
# credentials) and pass the key filter even though they contain an otherwise
# forbidden segment such as "session". Values still go through value redaction.
SAFE_IDENTIFIER_FIELD_KEYS: frozenset[str] = frozenset(
    {"auth_session_id", "auth_device_id"}
)

_FORBIDDEN_SEGMENTS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "authorization",
        "cookie",
        "cookies",
        "header",
        "headers",
        "query",
        "prompt",
        "traceback",
        "base64",
        "apikey",
        "session",
        "credential",
        "credentials",
        "email",
        "signature",
        "dsn",
    }
)

_FORBIDDEN_PAIRS: tuple[tuple[str, str], ...] = (
    ("api", "key"),
    ("private", "key"),
    ("access", "key"),
    ("raw", "url"),
    ("response", "body"),
    ("request", "body"),
    ("user", "message"),
    ("assistant", "response"),
    ("system", "prompt"),
    ("audio", "base64"),
    ("image", "base64"),
    ("result", "sha256"),
    ("exc", "text"),
    ("exc", "info"),
    ("stack", "trace"),
    ("error", "message"),
    ("exception", "message"),
)

# ``token_*`` keys whose trailing segment is a numeric/usage metric are safe to
# keep. Sensitive token names such as ``access_token`` are still stripped.
_TOKEN_METRIC_SEGMENTS: frozenset[str] = frozenset(
    {
        "count",
        "counts",
        "limit",
        "limits",
        "total",
        "totals",
        "usage",
        "budget",
        "max",
        "min",
        "remaining",
    }
)

_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "authorization",
    "cookie",
    "header",
    "query",
    "prompt",
    "traceback",
    "exc_text",
    "exc_info",
    "sha256",
)

SAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "invalid_config",
        "timeout",
        "cancelled",
        "permission_denied",
        "not_found",
        "connection_error",
        "validation_error",
        "rate_limited",
        "internal_error",
        "tool_outcome_unknown",
        "audit_write_failed",
        "logging_sink_failed",
        "logging_content_sink_unavailable",
        "logging_config_backfill_skipped",
        "io_error",
        "unavailable",
        "conflict",
        "quota_exceeded",
        "parse_error",
        "storage_error",
        "tool_loop_limit",
        "cancel_check_failed",
        "operation_failed",
    }
)

_DEFAULT_ERROR_CODE = "internal_error"

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_WINDOWS_DRIVE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|,;]*"
)
_UNC_PATH_RE = re.compile(r"\\\\[^\s\"'<>|,;]+")
_POSIX_ABSOLUTE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_/])/[^\s\"'<>|,;]+")
_TRAILING_PATH_PUNCTUATION = ".,;:!?)]}"

_DATA_URI_RE = re.compile(
    r"data:[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+[^\s\"'<>]*",
    re.IGNORECASE,
)
_URL_RE = re.compile(
    r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+|\bwww\.[^\s\"'<>]+",
    re.IGNORECASE,
)
_BARE_URL_WITH_QUERY_RE = re.compile(
    r"\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/[^\s\"'<>]*)?\?[^\s\"'<>]*"
)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----",
    re.DOTALL,
)
_HEADER_LINE_RE = re.compile(
    r"(?i)\b(proxy-authorization|authorization|set-cookie|cookie|x-api-key|api-key)"
    r"\b[ \t]*:[ \t]*[^\r\n]+"
)
_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]+"
)
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*\b"
)
_KNOWN_TOKEN_RE = re.compile(
    r"(?i)\b(?:sk|rk|pk)[-_][A-Za-z0-9_-]{8,}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{10,}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bAIza[0-9A-Za-z_-]{20,}\b"
    r"|\bya29\.[0-9A-Za-z_-]{10,}\b"
)
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b("
    r"password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|apikey|"
    r"authorization|cookie|cookies|set[_-]?cookie|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|token|"
    r"session[_-]?id|sessionid|session|csrf(?:token)?|jwt|bearer"
    r")\b[ \t]*[:=][ \t]*(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)
_HASH_FIELD_RE = re.compile(
    r"(?i)\b([a-z0-9_]*sha256[a-z0-9_]*)\b([ \t]*[:=][ \t]*)([^\s,;&]+)"
)
_HEX_HASH_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
_BASE64_BLOB_RE = re.compile(
    r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{24,}={0,2}(?![A-Za-z0-9+/=_-])"
)
_UUID_RE = re.compile(
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
)

_TRACEBACK_FRAME_RE = re.compile(
    r'^(?P<prefix>\s*(?:\|\s*)?)File "(?P<path>[^"]*)", line (?P<line>\d+)'
    r"(?P<rest>, in .+)?$"
)
_TRACEBACK_EXCEPTION_LINE_RE = re.compile(
    r"^(?P<prefix>\s*(?:\|\s*)?)(?P<name>[A-Za-z_][A-Za-z0-9_.]*)"
    r"(?P<extra>\s*\[[^\]]*\])?(?P<separator>:\s?)(?P<message>.*)$"
)
_TRACEBACK_PLAIN_EXCEPTION_RE = re.compile(
    r"^(?P<prefix>\s*(?:\|\s*)?)(?P<name>[A-Za-z_][A-Za-z0-9_.]*)"
    r"(?P<extra>\s*\[[^\]]*\])?$"
)
_TRACEBACK_MARKERS = frozenset(
    {
        "Traceback (most recent call last):",
        "During handling of the above exception, another exception occurred:",
        "The above exception was the direct cause of the following exception:",
        "Exception Group Traceback (most recent call last):",
    }
)
_EXCEPTION_NAME_SUFFIXES: tuple[str, ...] = (
    "Error",
    "Exception",
    "Warning",
    "Interrupt",
    "Exit",
    "Iteration",
    "Group",
    "Unavailable",
    "Conflict",
    "Missing",
    "Capacity",
    "Gone",
    "Busy",
    "Denied",
    "Invalid",
    "Timeout",
    "NotFound",
    "Full",
    "Exceeded",
)
_EXCEPTION_CLASS_RE = re.compile(r"[A-Z][A-Za-z0-9]*")


def _looks_like_base64(candidate: str) -> bool:
    """Return whether ``candidate`` has real Base64 characteristics.

    UUIDs and snake_case/kebab-case identifiers share the Base64 alphabet, so
    they are explicitly rejected to keep safe identifiers intact. A candidate
    must carry Base64 punctuation/padding, mixed case plus a digit, or be a
    pure uppercase blob without identifier separators.
    """

    core = candidate.rstrip("=")
    if len(core) < 24:
        return False
    if _UUID_RE.fullmatch(core):
        return False
    if "+" in core or "/" in core or candidate.endswith("="):
        return True
    has_upper = any("A" <= character <= "Z" for character in core)
    has_lower = any("a" <= character <= "z" for character in core)
    has_digit = any("0" <= character <= "9" for character in core)
    if _looks_like_separated_identifier(core):
        return False
    if has_upper and has_lower and has_digit:
        return True
    has_separator = "-" in core or "_" in core
    return has_upper and not has_lower and not has_separator


def _looks_like_separated_identifier(candidate: str) -> bool:
    """Return whether a ``-``/``_`` separated value is an identifier.

    Tool names such as ``Context7-get-upgrade-guide`` share the Base64 alphabet
    (mixed case and digits) but are kebab/snake identifiers, not encoded data.
    """

    if "-" not in candidate and "_" not in candidate:
        return False
    segments = re.split(r"[-_]", candidate)
    if any(not segment.isascii() or not segment.isalnum() for segment in segments):
        return False
    lowercase_words = sum(
        1 for segment in segments if segment.isalpha() and segment.islower()
    )
    return lowercase_words >= 1 and lowercase_words * 2 >= len(segments)


def _redact_base64_match(match: re.Match[str]) -> str:
    candidate = match.group(0)
    if _looks_like_base64(candidate):
        return "<redacted-base64>"
    return candidate


def _redact_hash_field(match: re.Match[str]) -> str:
    value = match.group(3)
    if value == "-" or value.startswith("<"):
        # Fixed placeholders such as ``result_sha256=-`` are not hashes and
        # stay readable for debugging.
        return match.group(0)
    return f"{match.group(1)}=<redacted-hash>"


def _normalize_key(key: str) -> str:
    camel_split = _CAMEL_BOUNDARY_RE.sub("_", key)
    return _NON_ALNUM_RE.sub("_", camel_split.lower()).strip("_")


def _is_forbidden_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if not normalized:
        return False
    if normalized in SAFE_IDENTIFIER_FIELD_KEYS:
        return False
    if normalized in FORBIDDEN_FIELD_KEYS:
        return True
    if "sha256" in normalized:
        return True
    if any(part in normalized for part in _FORBIDDEN_SUBSTRINGS):
        return True
    segments = normalized.split("_")
    if any(segment in _FORBIDDEN_SEGMENTS for segment in segments):
        return True
    if normalized == "token" or normalized.endswith("token"):
        return True
    if "token" in segments and segments[-1] not in _TOKEN_METRIC_SEGMENTS:
        return True
    if normalized.startswith("apikey") or normalized.endswith("apikey"):
        return True
    for left, right in _FORBIDDEN_PAIRS:
        for index in range(len(segments) - 1):
            if segments[index] == left and segments[index + 1] == right:
                return True
    return False


def filter_allowed_fields(
    fields: Mapping[str, Any],
    allowed_keys: Collection[str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Filter ``fields`` using an allowlist first, then strip forbidden keys.

    When ``allowed_keys`` is provided, only keys in that collection are kept.
    Regardless of ``allowed_keys`` (or when it is ``None``), keys matching
    :data:`FORBIDDEN_FIELD_KEYS`, sensitive segment patterns, ``*_sha256``
    suffixes, and other credential/content markers are removed.

    Returns ``(sanitized_fields, redacted_field_count)`` where the count is the
    number of input fields dropped (non-string keys, disallowed keys, and
    forbidden sensitive keys). Values are not inspected here; use
    :func:`sanitize_fields` for value redaction and length enforcement.

    Regex-based filtering alone cannot guarantee PII removal; the allowlist is
    the primary control.
    """

    if not isinstance(fields, Mapping):
        raise TypeError("fields must be a mapping")

    allowed: set[str] | None
    if allowed_keys is None:
        allowed = None
    elif isinstance(allowed_keys, str):
        allowed = {allowed_keys}
    else:
        allowed = set()
        for allowed_key in allowed_keys:
            if not isinstance(allowed_key, str):
                raise TypeError("allowed_keys must contain strings")
            allowed.add(allowed_key)

    sanitized: dict[str, Any] = {}
    redacted_field_count = 0
    for key, value in fields.items():
        if not isinstance(key, str):
            redacted_field_count += 1
            continue
        if allowed is not None and key not in allowed:
            redacted_field_count += 1
            continue
        if _is_forbidden_key(key):
            redacted_field_count += 1
            continue
        sanitized[key] = value
    return sanitized, redacted_field_count


def sanitize_control_chars(text: str) -> str:
    """Neutralize CR, LF, and ASCII/C0/C1 control characters in ``text``.

    Line breaks and control characters are replaced with visible escape
    sequences so user or external strings cannot forge additional log lines
    or inject terminal control sequences. Lone UTF-16 surrogates are escaped
    as well so the result is always safely UTF-8 encodable. The returned value
    contains no ``\\r``, ``\\n``, C0, DEL, C1, U+2028, or U+2029 characters.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")
    output: list[str] = []
    for character in text:
        code = ord(character)
        if character == "\n":
            output.append("\\n")
        elif character == "\r":
            output.append("\\r")
        elif character == "\t":
            output.append("\\t")
        elif character == "\u2028":
            output.append("\\u2028")
        elif character == "\u2029":
            output.append("\\u2029")
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            output.append(f"\\x{code:02x}")
        elif 0xD800 <= code <= 0xDFFF:
            output.append(f"\\u{code:04x}")
        else:
            output.append(character)
    return "".join(output)


def _safe_path_identifier(value: str) -> str:
    raw = value.strip()
    if not raw:
        return PATH_PLACEHOLDER
    normalized = raw.replace("\\", "/")
    if normalized.startswith("//"):
        prefix = "unc"
        rest = normalized[2:]
    elif re.match(r"^[A-Za-z]:/", normalized):
        prefix = "drive"
        rest = normalized[3:]
    elif normalized.startswith("/"):
        prefix = "posix"
        rest = normalized[1:]
    else:
        prefix = "relative"
        rest = normalized

    segments = [part for part in rest.split("/") if part not in ("", ".")]
    if not segments or ".." in segments:
        return PATH_PLACEHOLDER

    lowered = [segment.lower() for segment in segments]
    if prefix == "posix":
        if len(segments) == 1 and lowered[0] == "root":
            return PATH_PLACEHOLDER
        if len(segments) == 2 and lowered[0] in {"home", "users"}:
            return PATH_PLACEHOLDER
    elif prefix == "drive":
        if len(segments) == 1 and lowered[0] in {"users", "home"}:
            return PATH_PLACEHOLDER
        if len(segments) == 2 and lowered[0] in {
            "users",
            "home",
            "documents and settings",
        }:
            return PATH_PLACEHOLDER
    elif prefix == "unc" and len(segments) <= 2:
        return PATH_PLACEHOLDER

    basename = sanitize_control_chars(segments[-1])
    if not basename or "/" in basename or "\\" in basename:
        return PATH_PLACEHOLDER
    return basename


def _redact_path_match(match: re.Match[str]) -> str:
    matched = match.group(0)
    trailing = ""
    while matched and matched[-1] in _TRAILING_PATH_PUNCTUATION:
        trailing = matched[-1] + trailing
        matched = matched[:-1]
    if not matched:
        return match.group(0)
    return f"{_safe_path_identifier(matched)}{trailing}"


def _redact_embedded_paths(text: str) -> str:
    redacted = _UNC_PATH_RE.sub(_redact_path_match, text)
    redacted = _WINDOWS_DRIVE_PATH_RE.sub(_redact_path_match, redacted)
    return _POSIX_ABSOLUTE_PATH_RE.sub(_redact_path_match, redacted)


def _looks_like_absolute_path(value: str) -> bool:
    return bool(
        re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith(("\\\\", "/"))
    )


def redact_path(value: str) -> str:
    """Reduce absolute paths to a safe basename or placeholder.

    Windows drive paths (``C:\\...``), UNC paths (``\\\\server\\share\\...``),
    and POSIX paths (``/home/...``, ``/var/...``, ``/Users/...``) are reduced
    to their basename. Home/user directory roots such as ``/home/alice`` or
    ``C:\\Users\\alice`` become :data:`PATH_PLACEHOLDER` so the account name is
    never exposed. Embedded absolute paths in a larger string are replaced in
    place. Values containing ``://`` are routed through
    :func:`redact_sensitive_text` so URLs and their query tokens are redacted
    rather than returned verbatim.
    """

    if not isinstance(value, str):
        raise TypeError("value must be a string")
    stripped = value.strip()
    if not stripped:
        return value
    if _looks_like_absolute_path(stripped):
        return _safe_path_identifier(stripped)
    if "://" in value:
        return redact_sensitive_text(value)
    if value.startswith(("./", "../", ".\\", "..\\")):
        return _safe_path_identifier(value)
    if not any(character.isspace() for character in value) and (
        "/" in value or "\\" in value
    ):
        return _safe_path_identifier(value)
    return _redact_embedded_paths(sanitize_control_chars(value))


def redact_sensitive_text(text: str) -> str:
    """Redact sensitive patterns embedded in a free-form string value.

    This is a defense-in-depth safety net applied to allowed string fields. It
    replaces URLs (including queries), data URIs and Base64 blobs, authorization
    headers, Bearer/Basic credentials, JWT and known API-token shapes, sensitive
    ``key=value`` assignments, hash fields such as ``result_sha256``, private
    key blocks, and absolute paths. It then neutralizes control characters.

    Regex matching cannot guarantee that every PII or secret is found. Callers
    must still prefer allow-listed, structured, low-cardinality values.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if not text:
        return ""

    redacted = _DATA_URI_RE.sub("<redacted-data-uri>", text)
    redacted = _URL_RE.sub("<url>", redacted)
    redacted = _BARE_URL_WITH_QUERY_RE.sub("<url>", redacted)
    redacted = _PRIVATE_KEY_RE.sub("<redacted-private-key>", redacted)
    redacted = _HEADER_LINE_RE.sub(r"\1: <redacted>", redacted)
    redacted = _AUTH_SCHEME_RE.sub(r"\1 <redacted>", redacted)
    redacted = _JWT_RE.sub("<redacted-token>", redacted)
    redacted = _KNOWN_TOKEN_RE.sub("<redacted-token>", redacted)
    redacted = _SENSITIVE_ASSIGNMENT_RE.sub(r"\1=<redacted>", redacted)
    redacted = _HASH_FIELD_RE.sub(_redact_hash_field, redacted)
    redacted = _HEX_HASH_RE.sub("<redacted-hash>", redacted)
    redacted = _redact_embedded_paths(redacted)
    redacted = _BASE64_BLOB_RE.sub(_redact_base64_match, redacted)
    return sanitize_control_chars(redacted)


def _looks_like_exception_name(name: str) -> bool:
    """Return whether ``name`` is a plausible Python exception class name.

    Traceback text is attacker-influenced: a multi-line exception message can
    contain non-indented continuation lines that look like identifiers, tokens,
    or JWTs. Only names that are genuine exception classes are preserved:
    builtin ``BaseException`` subclasses and CamelCase dotted names whose final
    segment ends in a conventional exception suffix. Secret/token shapes and
    anything ``redact_sensitive_text`` would rewrite are always rejected.
    """

    if not name or len(name) > _MAX_FIELD_KEY_LENGTH:
        return False
    if not any(character.islower() for character in name):
        return False
    if redact_sensitive_text(name) != name:
        return False
    segments = name.split(".")
    if any(not segment.isidentifier() for segment in segments):
        return False
    if len(segments) == 1:
        builtin_candidate = getattr(builtins, name, None)
        if isinstance(builtin_candidate, type) and issubclass(
            builtin_candidate, BaseException
        ):
            return True
    final_segment = segments[-1]
    if not _EXCEPTION_CLASS_RE.fullmatch(final_segment):
        return False
    return final_segment.endswith(_EXCEPTION_NAME_SUFFIXES)


def _mask_traceback_extra(extra: str | None) -> str:
    """Return a safe placeholder for optional bracketed exception qualifiers."""

    if not extra:
        return ""
    return " <redacted-exception-extra>"


def sanitize_traceback_text(text: str) -> str:
    """Mask absolute paths, external messages, and secrets in a traceback.

    The formatter keeps only safe traceback structure: the traceback marker
    lines, frame locations reduced to a safe basename, and exception class
    names. Source lines and exception messages are replaced because they can
    carry raw source literals, external exception text, or user data. Known
    secret patterns are also removed from frame function names and any other
    text that remains. Control characters are neutralized per line so external
    text cannot forge additional log lines.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if not text:
        return ""

    lines: list[str] = []
    in_exception_message = False
    for raw_line in text.splitlines():
        line = sanitize_control_chars(raw_line)
        stripped = line.strip()
        if not stripped:
            lines.append("")
            continue
        if stripped in _TRACEBACK_MARKERS:
            lines.append(stripped)
            in_exception_message = False
            continue
        frame = _TRACEBACK_FRAME_RE.match(line)
        if frame is not None:
            prefix = frame.group("prefix")
            safe_path = redact_path(frame.group("path"))
            rest = frame.group("rest") or ""
            if rest:
                rest = redact_sensitive_text(rest)
            lines.append(
                f'{prefix}File "{safe_path}", line {frame.group("line")}{rest}'
            )
            in_exception_message = False
            continue
        if line[:1].isspace() and not stripped.startswith("|"):
            # Indented source lines can contain literal secrets or user data.
            lines.append("<redacted-traceback-line>")
            continue
        if not in_exception_message:
            exception_line = _TRACEBACK_EXCEPTION_LINE_RE.match(line)
            if exception_line is not None and _looks_like_exception_name(
                exception_line.group("name")
            ):
                lines.append(
                    f"{exception_line.group('prefix')}"
                    f"{exception_line.group('name')}"
                    f"{_mask_traceback_extra(exception_line.group('extra'))}"
                    f"{exception_line.group('separator')}"
                    "<redacted-exception-message>"
                )
                in_exception_message = True
                continue
            plain_exception = _TRACEBACK_PLAIN_EXCEPTION_RE.match(line)
            if plain_exception is not None and _looks_like_exception_name(
                plain_exception.group("name")
            ):
                lines.append(
                    f"{plain_exception.group('prefix')}"
                    f"{plain_exception.group('name')}"
                    f"{_mask_traceback_extra(plain_exception.group('extra'))}"
                )
                in_exception_message = True
                continue
        # Any non-indented line after an exception line is a continuation of
        # its message and must never be reproduced verbatim.
        lines.append("<redacted-traceback-line>")
    return "\n".join(lines)


def enforce_field_length(value: str, max_field_length: int = 2048) -> str:
    """Return ``value`` unchanged or a safe truncation marker within the limit.

    Overlong values are never sliced, because raw slicing can leak prefixes of
    secrets or user text. Instead a marker such as ``<truncated:len=5000>`` is
    returned. The marker is itself kept within ``max_field_length``.
    """

    if not isinstance(value, str):
        raise TypeError("value must be a string")
    if (
        isinstance(max_field_length, bool)
        or not isinstance(max_field_length, int)
        or max_field_length < 1
    ):
        raise ValueError("max_field_length must be a positive integer")
    if len(value) <= max_field_length:
        return value
    marker = f"<truncated:len={len(value)}>"
    if len(marker) <= max_field_length:
        return marker
    short_marker = "<truncated>"
    if len(short_marker) <= max_field_length:
        return short_marker
    return short_marker[:max_field_length]


def _escape_lone_surrogates(text: str) -> str:
    if not any(0xD800 <= ord(character) <= 0xDFFF for character in text):
        return text
    return "".join(
        f"\\u{ord(character):04x}"
        if 0xD800 <= ord(character) <= 0xDFFF
        else character
        for character in text
    )


def _fit_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text
    output: list[str] = []
    used = 0
    for character in text:
        size = len(character.encode("utf-8", errors="replace"))
        if used + size > max_bytes:
            break
        output.append(character)
        used += size
    return "".join(output)


def enforce_line_bytes(
    line: str,
    max_line_bytes: int = 16384,
    *,
    fallback_summary: str | None = None,
) -> str:
    """Keep a serialized line within ``max_line_bytes`` UTF-8 bytes safely.

    When the line exceeds the budget, raw content is never sliced. The function
    returns ``fallback_summary`` (sanitized and fitted to the byte budget) when
    provided and non-empty, otherwise a marker such as
    ``<truncated:bytes=40000>``. The result always fits within the budget.
    Lone UTF-16 surrogates are escaped so encoding never raises
    :class:`UnicodeEncodeError`.
    """

    if not isinstance(line, str):
        raise TypeError("line must be a string")
    if (
        isinstance(max_line_bytes, bool)
        or not isinstance(max_line_bytes, int)
        or max_line_bytes < 1
    ):
        raise ValueError("max_line_bytes must be a positive integer")
    safe_line = _escape_lone_surrogates(line)
    encoded = safe_line.encode("utf-8")
    if len(encoded) <= max_line_bytes:
        return safe_line

    if fallback_summary is not None:
        if not isinstance(fallback_summary, str):
            raise TypeError("fallback_summary must be a string or None")
        summary = sanitize_control_chars(fallback_summary)
        if summary:
            fitted_summary = _fit_utf8(summary, max_line_bytes)
            if fitted_summary:
                return fitted_summary

    marker = f"<truncated:bytes={len(encoded)}>"
    fitted_marker = _fit_utf8(marker, max_line_bytes)
    if fitted_marker:
        return fitted_marker
    return _fit_utf8("<truncated>", max_line_bytes)


def classify_exception(
    exc: BaseException,
    *,
    default_reason: str = _DEFAULT_ERROR_CODE,
) -> tuple[str, str]:
    """Classify an exception as ``(class_name, safe_reason_code)``.

    The returned class name comes from ``type(exc).__name__``; the reason code
    is always a member of :data:`SAFE_ERROR_CODES`. ``str(exc)``, exception
    arguments, traceback frames, filenames, and external messages are never
    included. ``default_reason`` must itself be a safe code; unknown values
    fall back to ``internal_error``.
    """

    if not isinstance(exc, BaseException):
        raise TypeError("exc must be a BaseException")

    fallback_code = (
        default_reason if default_reason in SAFE_ERROR_CODES else _DEFAULT_ERROR_CODE
    )

    code: str | None = None
    if isinstance(exc, asyncio.CancelledError):
        code = "cancelled"
    elif isinstance(exc, TimeoutError):
        code = "timeout"
    elif isinstance(exc, PermissionError):
        code = "permission_denied"
    elif isinstance(exc, (FileNotFoundError, LookupError)):
        code = "not_found"
    elif isinstance(exc, ConnectionError):
        code = "connection_error"
    elif isinstance(exc, (ValueError, TypeError, UnicodeError)):
        code = "validation_error"
    elif isinstance(exc, OSError):
        code = "io_error"
    elif isinstance(exc, KeyboardInterrupt):
        code = "cancelled"

    if code is None:
        lowered_name = type(exc).__name__.lower()
        if "ratelimit" in lowered_name or "rate_limit" in lowered_name:
            code = "rate_limited"
        elif "timeout" in lowered_name or "timedout" in lowered_name:
            code = "timeout"
        elif "cancel" in lowered_name:
            code = "cancelled"
        elif (
            "permission" in lowered_name
            or "forbidden" in lowered_name
            or "unauthorized" in lowered_name
        ):
            code = "permission_denied"
        elif "notfound" in lowered_name or "not_found" in lowered_name:
            code = "not_found"
        elif "connection" in lowered_name:
            code = "connection_error"
        elif "validation" in lowered_name or "invalid" in lowered_name:
            code = "validation_error"
        elif "audit" in lowered_name:
            code = "audit_write_failed"
        elif "outcomeunknown" in lowered_name or "unknownoutcome" in lowered_name:
            code = "tool_outcome_unknown"

    if code is None or code not in SAFE_ERROR_CODES:
        code = fallback_code

    raw_name = type(exc).__name__
    safe_name = sanitize_control_chars(raw_name).strip()
    if not safe_name or len(safe_name) > _MAX_FIELD_KEY_LENGTH:
        safe_name = "Exception"
    return safe_name, code


def _sanitize_value(
    value: Any,
    *,
    max_field_length: int,
    depth: int,
    seen: set[int],
) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return "<non-finite-float>"
        return value
    if isinstance(value, str):
        if len(value) > max_field_length:
            return enforce_field_length(value, max_field_length)
        return enforce_field_length(
            redact_sensitive_text(value),
            max_field_length,
        )
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<redacted-bytes:len={len(value)}>"
    if isinstance(value, BaseException):
        exc_name, code = classify_exception(value)
        return f"<exception:{exc_name}:{code}>"
    if isinstance(value, Mapping):
        if depth >= _MAX_NESTING_DEPTH:
            return "<redacted:nesting>"
        if id(value) in seen:
            return "<redacted:cycle>"
        seen.add(id(value))
        try:
            nested, nested_redacted = filter_allowed_fields(value, None)
            result: dict[str, Any] = {}
            for nested_key, nested_value in nested.items():
                if not isinstance(nested_key, str):
                    continue
                safe_key = enforce_field_length(
                    sanitize_control_chars(nested_key),
                    max_field_length,
                )
                if not safe_key:
                    continue
                result[safe_key] = _sanitize_value(
                    nested_value,
                    max_field_length=max_field_length,
                    depth=depth + 1,
                    seen=seen,
                )
            if nested_redacted > 0:
                result["redacted_field_count"] = nested_redacted
            return result
        finally:
            seen.discard(id(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth >= _MAX_NESTING_DEPTH:
            return "<redacted:nesting>"
        if id(value) in seen:
            return "<redacted:cycle>"
        seen.add(id(value))
        try:
            return [
                _sanitize_value(
                    item,
                    max_field_length=max_field_length,
                    depth=depth + 1,
                    seen=seen,
                )
                for item in value
            ]
        finally:
            seen.discard(id(value))
    return f"<redacted-object:{sanitize_control_chars(type(value).__name__)}>"


def sanitize_fields(
    fields: Mapping[str, Any],
    *,
    allowed_keys: Collection[str] | None = None,
    max_field_length: int = 2048,
) -> dict[str, Any]:
    """Apply allowlist filtering, value redaction, and length limits.

    This is the single entry point for turning event ``fields`` into safe log
    output. It first calls :func:`filter_allowed_fields`, then sanitizes each
    remaining value:

    * strings get :func:`redact_sensitive_text` and :func:`enforce_field_length`
    * bytes-like values become length-only markers
    * exceptions become ``<exception:ClassName:safe_code>`` markers
    * nested mappings/lists are recursively filtered with depth and cycle guards
    * unknown objects become type-name markers (``str``/``repr`` are never called)

    When fields are dropped, a ``redacted_field_count`` aggregate is added.
    Regex redaction is a safety net only; allowlists and structured values are
    the primary privacy control and regex alone does not guarantee PII removal.
    """

    if not isinstance(fields, Mapping):
        raise TypeError("fields must be a mapping")
    if (
        isinstance(max_field_length, bool)
        or not isinstance(max_field_length, int)
        or max_field_length < 1
    ):
        raise ValueError("max_field_length must be a positive integer")

    filtered, redacted_field_count = filter_allowed_fields(fields, allowed_keys)
    filtered.pop("redacted_field_count", None)

    sanitized: dict[str, Any] = {}
    seen: set[int] = set()
    for key, value in filtered.items():
        if not isinstance(key, str):
            redacted_field_count += 1
            continue
        safe_key = enforce_field_length(
            sanitize_control_chars(key),
            max_field_length,
        )
        if not safe_key:
            redacted_field_count += 1
            continue
        sanitized[safe_key] = _sanitize_value(
            value,
            max_field_length=max_field_length,
            depth=0,
            seen=seen,
        )

    if redacted_field_count > 0:
        sanitized["redacted_field_count"] = redacted_field_count
    return sanitized
