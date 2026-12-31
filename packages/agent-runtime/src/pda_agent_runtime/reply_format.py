"""Incremental parser for the Main agent's JSONC chat response envelope.

The Main prompt asks for ``{"chat": ..., "voice": ..., "widget": []}`` in JSONC
for normal chat responses. Responses that are not normal chat responses (for
example tool calls) may ignore that prompt and stream plain text instead. This
parser decodes the ``chat`` and ``voice`` string fields as they stream and
falls back to treating the whole reply as both chat and voice text when the
reply is not a JSONC object. ``ReplyFinish.diagnostics`` carries structural
parse metadata (lengths, counts, flags, mode, recovery path) without storing
raw reply text.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pda_logging import LogLevel, get_logger, get_trace

type ReplyField = Literal["chat", "voice"]
type RawJsoncSink = Callable[[str, str | None], None]

_REPLY_LOGGER = get_logger("reply_format")


class ReplyRecoveryPath(StrEnum):
    """Recovery branch taken by :class:`ReplyStreamParser` when finishing.

    The values mirror the parser's actual branches. ``JSON_RAW_TEXT_FALLBACK``
    covers the JSON-object-without-chat-fields branch that reuses raw text.
    """

    JSON_OK = "json_ok"
    PLAIN_TEXT_FALLBACK = "plain_text_fallback"
    PARTS_ERROR_TEXT_FALLBACK = "parts_error_text_fallback"
    PARTS_TEXT_DERIVED = "parts_text_derived"
    CHAT_VOICE_MIRRORED = "chat_voice_mirrored"
    EMPTY_REPLY_FALLBACK = "empty_reply_fallback"
    JSON_RAW_TEXT_FALLBACK = "json_raw_text_fallback"


def raw_jsonc_dedup_key() -> str | None:
    """Return a deterministic raw-JSONC dedup key for the active trace.

    The key is tied to the active ``trace_id``, ``turn_id``, ``request_id``,
    ``attempt`` and ``retry_index`` when present. Missing values are omitted
    rather than fabricated. When no trace identity is active, returns ``None``.
    """
    trace = get_trace()
    if trace is None:
        return None
    parts: list[str] = []
    for name in ("trace_id", "turn_id", "request_id", "attempt", "retry_index"):
        value = getattr(trace, name)
        if value is not None:
            parts.append(f"{name}={value}")
    if not parts:
        return None
    return "reply_format.raw_model_jsonc:" + "|".join(parts)


@dataclass(frozen=True, slots=True)
class ReplyDelta:
    field: ReplyField
    text: str


@dataclass(frozen=True, slots=True)
class ReplyContent:
    chat: str
    voice: str
    parts: object | None = None
    version: object | None = None
    parts_error: bool = False


@dataclass(frozen=True, slots=True)
class ReplyParseDiagnostics:
    """Structural metadata for a finished reply parse.

    The model stores only presence, lengths, counts, type distribution,
    validity flags, the parsed version, parser mode, and the recovery path.
    It never stores raw reply text, chat/voice content, part text, user input,
    or prompts. ``to_log_fields`` returns the same metadata as a flat,
    log-safe mapping.

    ``version`` is the actual parsed version on success and ``-1`` when the
    version is missing or invalid. ``chat_voice_mirrored`` is true when the
    parser copied one field into the other, including plain-text and
    parts-derived fallbacks. ``parts_valid`` checks parser-level structural and
    part-type validity: ``parts`` parsed as a list without ``parts_error`` and
    every item is a dict whose ``type`` is an allowlisted part type
    (``"text"`` or ``"widget"``). Full schema validation still happens later in
    ``validate_reply_parts``. ``parts_type_counts`` only ever uses allowlisted
    part types plus ``"unknown"`` as keys, never arbitrary model-emitted
    strings. The legacy ``widget`` key is always ignored by the parser, so
    ``legacy_widget_ignored`` mirrors ``legacy_widget_present``.
    """

    version: int
    chat_present: bool
    chat_length: int
    voice_present: bool
    voice_length: int
    chat_voice_mirrored: bool
    parts_count: int
    parts_type_counts: dict[str, int]
    parts_valid: bool
    legacy_widget_present: bool
    legacy_widget_ignored: bool
    parts_error: bool
    mode: Literal["detect", "json", "plain"]
    recovery_path: ReplyRecoveryPath

    def to_log_fields(self) -> dict[str, Any]:
        """Return safe structured log fields without raw reply content."""
        return {
            "version": self.version,
            "chat_present": self.chat_present,
            "chat_length": self.chat_length,
            "voice_present": self.voice_present,
            "voice_length": self.voice_length,
            "chat_voice_mirrored": self.chat_voice_mirrored,
            "parts_count": self.parts_count,
            "parts_type_counts": dict(self.parts_type_counts),
            "parts_valid": self.parts_valid,
            "legacy_widget_present": self.legacy_widget_present,
            "legacy_widget_ignored": self.legacy_widget_ignored,
            "parts_error": self.parts_error,
            "mode": self.mode,
            "recovery_path": self.recovery_path.value,
        }


@dataclass(frozen=True, slots=True)
class ReplyFinish:
    deltas: tuple[ReplyDelta, ...]
    content: ReplyContent
    diagnostics: ReplyParseDiagnostics


_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_OPENERS = {"{": "}", "[": "]"}
_CLOSERS = {"}", "]"}
_INVALID = object()


class ReplyStreamParser:
    """Parse streamed Main reply deltas into chat and voice text.

    ``feed`` is called for each LLM text delta and returns the decoded
    ``chat``/``voice`` pieces that are safe to publish immediately. ``finish``
    returns any held-back pieces and the final stored chat/voice content.
    """

    def __init__(
        self,
        raw_jsonc_sink: RawJsoncSink | None = None,
        *,
        log_raw_model_jsonc: bool = False,
        already_captured_dedup_keys: set[str] | None = None,
    ) -> None:
        if raw_jsonc_sink is not None and not callable(raw_jsonc_sink):
            raise TypeError("raw_jsonc_sink must be callable or None")
        if not isinstance(log_raw_model_jsonc, bool):
            raise TypeError("log_raw_model_jsonc must be a bool")
        if already_captured_dedup_keys is not None and not isinstance(
            already_captured_dedup_keys, set
        ):
            raise TypeError("already_captured_dedup_keys must be a set or None")
        self._raw_jsonc_sink = raw_jsonc_sink
        self._log_raw_model_jsonc = log_raw_model_jsonc
        self._already_captured_dedup_keys = already_captured_dedup_keys
        self._mode: Literal["detect", "json", "plain", "done"] = "detect"
        self._state = "detect"
        self._buffer = ""
        self._raw: list[str] = []
        self._chat: list[str] = []
        self._voice: list[str] = []
        self._finished = False
        self._voice_emitted = False

        self._key_raw = ""
        self._key: str | None = None
        self._string_field: ReplyField | None = None
        self._skip_stack: list[str] = []
        self._skip_in_string = False
        self._skip_escape = False
        self._capture_key: str | None = None
        self._capture_buf: list[str] = []
        self._capture_stack: list[str] = []
        self._capture_in_string = False
        self._capture_escape = False
        self._captured: dict[str, object] = {}
        self._legacy_widget_present = False

    @property
    def finished(self) -> bool:
        return self._finished

    def feed(self, text: str) -> list[ReplyDelta]:
        if self._finished:
            raise RuntimeError("ReplyStreamParser.feed called after finish")
        if not text:
            return []
        self._raw.append(text)
        if self._mode == "plain":
            self._chat.append(text)
            self._voice.append(text)
            self._voice_emitted = True
            return [ReplyDelta("chat", text), ReplyDelta("voice", text)]
        self._buffer += text
        return self._drain(final=False)

    def finish(
        self,
        *,
        raw_jsonc_sink: RawJsoncSink | None = None,
        log_raw_model_jsonc: bool | None = None,
        already_captured_dedup_keys: set[str] | None = None,
    ) -> ReplyFinish:
        if self._finished:
            raise RuntimeError("ReplyStreamParser.finish called twice")
        if raw_jsonc_sink is not None and not callable(raw_jsonc_sink):
            raise TypeError("raw_jsonc_sink must be callable or None")
        if log_raw_model_jsonc is not None and not isinstance(
            log_raw_model_jsonc, bool
        ):
            raise TypeError("log_raw_model_jsonc must be a bool or None")
        if already_captured_dedup_keys is not None and not isinstance(
            already_captured_dedup_keys, set
        ):
            raise TypeError("already_captured_dedup_keys must be a set or None")
        effective_sink = (
            raw_jsonc_sink
            if raw_jsonc_sink is not None
            else self._raw_jsonc_sink
        )
        effective_log_raw = (
            log_raw_model_jsonc
            if log_raw_model_jsonc is not None
            else self._log_raw_model_jsonc
        )
        effective_keys = (
            already_captured_dedup_keys
            if already_captured_dedup_keys is not None
            else self._already_captured_dedup_keys
        )
        self._finished = True
        deltas = self._drain(final=True)
        current_mode = self._mode
        mode: Literal["detect", "json", "plain"] = (
            "detect" if current_mode == "done" else current_mode
        )
        raw = "".join(self._raw)
        chat = "".join(self._chat)
        voice = "".join(self._voice)
        parts = self._captured.get("parts")
        version = self._captured.get("version")
        parts_error = parts is _INVALID
        if parts is _INVALID:
            parts = None
        if version is _INVALID:
            version = -1

        if self._mode != "json":
            mirrored = self._mode == "plain"
            if self._mode == "detect" and raw:
                deltas.append(ReplyDelta("chat", raw))
                deltas.append(ReplyDelta("voice", raw))
                self._chat.append(raw)
                self._voice.append(raw)
                chat = voice = raw
                mirrored = True
            recovery_path = (
                ReplyRecoveryPath.PLAIN_TEXT_FALLBACK
                if self._mode == "plain" or mirrored
                else ReplyRecoveryPath.EMPTY_REPLY_FALLBACK
            )
            self._mode = "done"
            diagnostics = _build_diagnostics(
                version=version,
                chat=chat,
                voice=voice,
                chat_voice_mirrored=mirrored,
                parts=parts,
                parts_error=parts_error,
                legacy_widget_present=self._legacy_widget_present,
                mode=mode,
                recovery_path=recovery_path,
            )
            return self._finalize(
                ReplyFinish(
                    tuple(deltas),
                    ReplyContent(
                        chat=chat,
                        voice=voice,
                        parts=parts,
                        version=version,
                        parts_error=parts_error,
                    ),
                    diagnostics,
                ),
                raw=raw,
                raw_jsonc_sink=effective_sink,
                log_raw_model_jsonc=effective_log_raw,
                already_captured_dedup_keys=effective_keys,
            )

        mirrored = False
        if not chat and not voice:
            derived = None if parts_error else _parts_text(parts)
            if derived is not None:
                chat = voice = derived
                deltas.append(ReplyDelta("chat", chat))
                deltas.append(ReplyDelta("voice", voice))
                self._voice_emitted = True
                mirrored = True
                recovery_path = ReplyRecoveryPath.PARTS_TEXT_DERIVED
            elif raw:
                deltas.append(ReplyDelta("chat", raw))
                deltas.append(ReplyDelta("voice", raw))
                chat = voice = raw
                self._voice_emitted = True
                mirrored = True
                recovery_path = (
                    ReplyRecoveryPath.PARTS_ERROR_TEXT_FALLBACK
                    if parts_error
                    else ReplyRecoveryPath.JSON_RAW_TEXT_FALLBACK
                )
            else:
                recovery_path = ReplyRecoveryPath.EMPTY_REPLY_FALLBACK
        else:
            if not chat:
                chat = voice
                deltas.append(ReplyDelta("chat", chat))
                mirrored = True
            if not voice:
                voice = chat
                if not self._voice_emitted:
                    deltas.append(ReplyDelta("voice", voice))
                    self._voice_emitted = True
                mirrored = True
            recovery_path = (
                ReplyRecoveryPath.CHAT_VOICE_MIRRORED
                if mirrored
                else ReplyRecoveryPath.JSON_OK
            )
        self._mode = "done"
        diagnostics = _build_diagnostics(
            version=version,
            chat=chat,
            voice=voice,
            chat_voice_mirrored=mirrored,
            parts=parts,
            parts_error=parts_error,
            legacy_widget_present=self._legacy_widget_present,
            mode=mode,
            recovery_path=recovery_path,
        )
        return self._finalize(
            ReplyFinish(
                tuple(deltas),
                ReplyContent(
                    chat=chat,
                    voice=voice,
                    parts=parts,
                    version=version,
                    parts_error=parts_error,
                ),
                diagnostics,
            ),
            raw=raw,
            raw_jsonc_sink=effective_sink,
            log_raw_model_jsonc=effective_log_raw,
            already_captured_dedup_keys=effective_keys,
        )

    def _finalize(
        self,
        result: ReplyFinish,
        *,
        raw: str,
        raw_jsonc_sink: RawJsoncSink | None,
        log_raw_model_jsonc: bool,
        already_captured_dedup_keys: set[str] | None,
    ) -> ReplyFinish:
        _emit_reply_parse_finished(result.diagnostics)
        _capture_raw_model_jsonc(
            raw,
            sink=raw_jsonc_sink,
            log_raw_model_jsonc=log_raw_model_jsonc,
            already_captured_dedup_keys=already_captured_dedup_keys,
        )
        return result

    def _drain(self, *, final: bool) -> list[ReplyDelta]:
        out_chat: list[str] = []
        out_voice: list[str] = []
        buf = self._buffer
        i = 0
        n = len(buf)

        while True:
            state = self._state

            if state == "detect":
                start = i
                i, blocked = _skip_ws_comments(buf, i, final)
                if blocked:
                    break
                if i >= n:
                    if final:
                        self._mode = "done"
                        self._state = "done"
                    else:
                        i = start
                    break
                char = buf[i]
                if char == "{":
                    self._mode = "json"
                    self._state = "expect_key_or_end"
                    i += 1
                    continue
                if char == "`":
                    if n - i < 3 and not final:
                        i = start
                        break
                    if buf.startswith("```", i):
                        newline = buf.find("\n", i + 3)
                        if newline == -1:
                            if not final:
                                i = start
                                break
                            i = n
                            self._mode = "done"
                            self._state = "done"
                            break
                        i = newline + 1
                        continue
                self._mode = "plain"
                self._state = "plain"
                i = start
                continue

            if state == "plain":
                remainder = buf[i:]
                if remainder:
                    out_chat.append(remainder)
                    out_voice.append(remainder)
                i = n
                break

            if state == "done":
                i = n
                break

            if state == "expect_key_or_end":
                i, blocked = _skip_ws_comments(buf, i, final)
                if blocked or i >= n:
                    break
                char = buf[i]
                if char == "}":
                    i += 1
                    self._state = "done"
                    continue
                if char == '"':
                    i += 1
                    self._key_raw = ""
                    self._state = "key_string"
                    continue
                self._state = "done"
                continue

            if state == "key_string":
                waiting = False
                while i < n:
                    char = buf[i]
                    if char == '"':
                        i += 1
                        try:
                            key = json.loads('"' + self._key_raw + '"')
                        except ValueError, TypeError:
                            key = ""
                        self._key = key if isinstance(key, str) else ""
                        self._key_raw = ""
                        self._state = "after_key"
                        break
                    if char == "\\":
                        if i + 1 >= n:
                            if not final:
                                waiting = True
                                break
                            self._key_raw += "\\"
                            i += 1
                            continue
                        if buf[i + 1] == "u":
                            if i + 6 > n:
                                if not final:
                                    waiting = True
                                    break
                                self._key_raw += buf[i:]
                                i = n
                                continue
                            self._key_raw += buf[i : i + 6]
                            i += 6
                            continue
                        self._key_raw += buf[i : i + 2]
                        i += 2
                        continue
                    self._key_raw += char
                    i += 1
                if waiting or i >= n:
                    break
                continue

            if state == "after_key":
                i, blocked = _skip_ws_comments(buf, i, final)
                if blocked or i >= n:
                    break
                if buf[i] == ":":
                    i += 1
                    if self._key == "widget":
                        self._legacy_widget_present = True
                    self._state = "value_start"
                    continue
                self._state = "done"
                continue

            if state == "value_start":
                i, blocked = _skip_ws_comments(buf, i, final)
                if blocked or i >= n:
                    break
                char = buf[i]
                if char == '"':
                    i += 1
                    if self._key == "chat":
                        self._string_field = "chat"
                        self._state = "string"
                    elif self._key == "voice":
                        self._string_field = "voice"
                        self._state = "string"
                    else:
                        self._state = "skip_string"
                    continue
                if char in _OPENERS:
                    if self._key in {"parts", "widget"}:
                        self._capture_key = self._key
                        self._capture_buf = [char]
                        self._capture_stack = [_OPENERS[char]]
                        self._capture_in_string = False
                        self._capture_escape = False
                        i += 1
                        self._state = "capture_container"
                        continue
                    self._skip_stack = [_OPENERS[char]]
                    i += 1
                    self._skip_in_string = False
                    self._skip_escape = False
                    self._state = "skip_container"
                    continue
                if self._key == "version":
                    self._capture_key = "version"
                    self._capture_buf = []
                    self._capture_in_string = False
                    self._capture_escape = False
                    self._state = "capture_primitive"
                    continue
                self._state = "skip_primitive"
                continue

            if state == "string":
                field = self._string_field
                if field is None:
                    self._state = "done"
                    continue
                piece: list[str] = []
                waiting = False
                while i < n:
                    char = buf[i]
                    if char == '"':
                        i += 1
                        self._state = "after_value"
                        break
                    if char == "\\":
                        if i + 1 >= n:
                            if not final:
                                waiting = True
                                break
                            piece.append("\\")
                            i += 1
                            continue
                        escape = buf[i + 1]
                        if escape == "u":
                            if i + 6 > n:
                                if not final:
                                    waiting = True
                                    break
                                piece.append(buf[i:])
                                i = n
                                continue
                            try:
                                code = int(buf[i + 2 : i + 6], 16)
                            except ValueError:
                                piece.append(buf[i : i + 2])
                                i += 2
                                continue
                            if 0xD800 <= code <= 0xDBFF:
                                if i + 12 <= n and buf[i + 6 : i + 8] == "\\u":
                                    try:
                                        low = int(buf[i + 8 : i + 12], 16)
                                    except ValueError:
                                        low = 0
                                    if 0xDC00 <= low <= 0xDFFF:
                                        code = (
                                            0x10000
                                            + ((code - 0xD800) << 10)
                                            + (low - 0xDC00)
                                        )
                                        i += 12
                                    else:
                                        i += 6
                                elif not final:
                                    waiting = True
                                    break
                                else:
                                    i += 6
                            else:
                                i += 6
                            try:
                                piece.append(chr(code))
                            except ValueError:
                                pass
                            continue
                        piece.append(_SIMPLE_ESCAPES.get(escape, escape))
                        i += 2
                        continue
                    piece.append(char)
                    i += 1
                if piece:
                    text = "".join(piece)
                    if field == "chat":
                        out_chat.append(text)
                    else:
                        out_voice.append(text)
                        self._voice_emitted = True
                if waiting or (i >= n and self._state == "string"):
                    break
                continue

            if state == "capture_container":
                segment_start = i
                completed = False
                blocked = False
                while i < n:
                    if not self._capture_in_string:
                        i, blocked = _skip_ws_comments(buf, i, final)
                        if blocked or i >= n:
                            break
                    char = buf[i]
                    if self._capture_in_string:
                        if self._capture_escape:
                            self._capture_escape = False
                        elif char == "\\":
                            self._capture_escape = True
                        elif char == '"':
                            self._capture_in_string = False
                        i += 1
                        continue
                    if char == '"':
                        self._capture_in_string = True
                        i += 1
                        continue
                    if char in _OPENERS:
                        self._capture_stack.append(_OPENERS[char])
                        i += 1
                        continue
                    if char in _CLOSERS:
                        if self._capture_stack and char == self._capture_stack[-1]:
                            self._capture_stack.pop()
                            i += 1
                            if not self._capture_stack:
                                completed = True
                                break
                            continue
                        self._capture_buf.append(buf[segment_start:i])
                        self._captured[self._capture_key or ""] = _INVALID
                        self._capture_key = None
                        self._state = "after_value"
                        i += 1
                        completed = True
                        break
                    i += 1
                self._capture_buf.append(buf[segment_start:i])
                if self._capture_key is None:
                    continue
                if completed:
                    key = self._capture_key
                    self._capture_key = None
                    text = "".join(self._capture_buf)
                    try:
                        self._captured[key] = json.loads(_strip_jsonc(text))
                    except ValueError, TypeError:
                        self._captured[key] = _INVALID
                    self._capture_buf = []
                    self._state = "after_value"
                    continue
                if blocked or i >= n:
                    break
                continue

            if state == "capture_primitive":
                segment_start = i
                while i < n:
                    char = buf[i]
                    if self._capture_in_string:
                        if self._capture_escape:
                            self._capture_escape = False
                        elif char == "\\":
                            self._capture_escape = True
                        elif char == '"':
                            self._capture_in_string = False
                        i += 1
                        continue
                    if char == '"':
                        self._capture_in_string = True
                        i += 1
                        continue
                    if char in " \t\r\n,}/":
                        break
                    i += 1
                self._capture_buf.append(buf[segment_start:i])
                if self._capture_in_string and i >= n and not final:
                    break
                if i >= n and not final:
                    break
                key = self._capture_key or "version"
                self._capture_key = None
                text = "".join(self._capture_buf).strip()
                self._capture_buf = []
                try:
                    self._captured[key] = json.loads(text)
                except ValueError, TypeError:
                    self._captured[key] = _INVALID
                self._state = "after_value"
                continue

            if state == "skip_string":
                waiting = False
                while i < n:
                    char = buf[i]
                    if char == "\\":
                        if i + 1 >= n:
                            if not final:
                                waiting = True
                                break
                            i += 1
                            continue
                        i += 2
                        continue
                    if char == '"':
                        i += 1
                        self._state = "after_value"
                        break
                    i += 1
                if waiting or (i >= n and self._state == "skip_string"):
                    break
                continue

            if state == "skip_container":
                blocked = False
                while i < n:
                    if not self._skip_in_string:
                        i, blocked = _skip_ws_comments(buf, i, final)
                        if blocked or i >= n:
                            break
                    char = buf[i]
                    if self._skip_in_string:
                        if self._skip_escape:
                            self._skip_escape = False
                        elif char == "\\":
                            self._skip_escape = True
                        elif char == '"':
                            self._skip_in_string = False
                        i += 1
                        continue
                    if char == '"':
                        self._skip_in_string = True
                        i += 1
                        continue
                    if char in _OPENERS:
                        self._skip_stack.append(_OPENERS[char])
                        i += 1
                        continue
                    if char in _CLOSERS:
                        if self._skip_stack and char == self._skip_stack[-1]:
                            self._skip_stack.pop()
                            i += 1
                            if not self._skip_stack:
                                self._state = "after_value"
                                break
                            continue
                        self._state = "done"
                        i += 1
                        break
                    i += 1
                if blocked or (i >= n and self._state == "skip_container"):
                    break
                continue

            if state == "skip_primitive":
                while i < n:
                    if buf[i] in " \t\r\n,}/":
                        self._state = "after_value"
                        break
                    i += 1
                else:
                    if final:
                        self._state = "after_value"
                if i >= n and self._state == "skip_primitive":
                    break
                continue

            if state == "after_value":
                i, blocked = _skip_ws_comments(buf, i, final)
                if blocked or i >= n:
                    break
                char = buf[i]
                if char == ",":
                    i += 1
                    self._state = "expect_key_or_end"
                    continue
                if char == "}":
                    i += 1
                    self._state = "done"
                    continue
                self._state = "done"
                continue

            break

        self._buffer = buf[i:]
        deltas: list[ReplyDelta] = []
        if out_chat:
            text = "".join(out_chat)
            self._chat.append(text)
            deltas.append(ReplyDelta("chat", text))
        if out_voice:
            text = "".join(out_voice)
            self._voice.append(text)
            self._voice_emitted = True
            deltas.append(ReplyDelta("voice", text))
        return deltas


def _diagnostics_version(version: object) -> int:
    if isinstance(version, bool) or not isinstance(version, int):
        return -1
    return version


_ALLOWED_PART_TYPES = frozenset({"text", "widget"})


def _parts_type_counts(parts: object) -> dict[str, int]:
    """Count part types using only allowlisted names plus ``"unknown"``.

    Arbitrary model-emitted strings are never copied into the keys, so raw
    model output cannot leak into diagnostics.
    """
    if not isinstance(parts, list):
        return {}
    counts: dict[str, int] = {}
    for item in parts:
        part_type: object = None
        if isinstance(item, dict):
            part_type = item.get("type")
        key = (
            part_type
            if isinstance(part_type, str) and part_type in _ALLOWED_PART_TYPES
            else "unknown"
        )
        counts[key] = counts.get(key, 0) + 1
    return counts


def _parts_structurally_valid(parts: object, parts_error: bool) -> bool:
    """Parser-level validity: list, no parse error, allowlisted part types."""
    return (
        isinstance(parts, list)
        and not parts_error
        and all(
            isinstance(item, dict)
            and isinstance(item.get("type"), str)
            and item.get("type") in _ALLOWED_PART_TYPES
            for item in parts
        )
    )


def _build_diagnostics(
    *,
    version: object,
    chat: str,
    voice: str,
    chat_voice_mirrored: bool,
    parts: object,
    parts_error: bool,
    legacy_widget_present: bool,
    mode: Literal["detect", "json", "plain"],
    recovery_path: ReplyRecoveryPath,
) -> ReplyParseDiagnostics:
    return ReplyParseDiagnostics(
        version=_diagnostics_version(version),
        chat_present=bool(chat),
        chat_length=len(chat),
        voice_present=bool(voice),
        voice_length=len(voice),
        chat_voice_mirrored=chat_voice_mirrored,
        parts_count=len(parts) if isinstance(parts, list) else 0,
        parts_type_counts=_parts_type_counts(parts),
        parts_valid=_parts_structurally_valid(parts, parts_error),
        legacy_widget_present=legacy_widget_present,
        legacy_widget_ignored=legacy_widget_present,
        parts_error=parts_error,
        mode=mode,
        recovery_path=recovery_path,
    )


def _emit_reply_parse_finished(diagnostics: ReplyParseDiagnostics) -> None:
    level = (
        LogLevel.WARNING
        if diagnostics.parts_error or diagnostics.version == -1
        else LogLevel.INFO
    )
    outcome = (
        "ok"
        if diagnostics.recovery_path == ReplyRecoveryPath.JSON_OK
        else "fallback"
    )
    _REPLY_LOGGER.emit(
        "reply.parse.finished",
        level=level,
        message="reply parse finished",
        outcome=outcome,
        reason=diagnostics.recovery_path.value,
        fields=diagnostics.to_log_fields(),
    )


def _capture_raw_model_jsonc(
    raw: str,
    *,
    sink: RawJsoncSink | None,
    log_raw_model_jsonc: bool,
    already_captured_dedup_keys: set[str] | None,
) -> None:
    if not log_raw_model_jsonc or sink is None or not raw:
        return
    dedup_key = raw_jsonc_dedup_key()
    if (
        dedup_key is not None
        and already_captured_dedup_keys is not None
        and dedup_key in already_captured_dedup_keys
    ):
        return
    try:
        sink(raw, dedup_key)
    except Exception:  # noqa: BLE001 - content sink failure must not break reply
        _REPLY_LOGGER.emit(
            "reply.parse.raw_jsonc_capture_failed",
            level=LogLevel.WARNING,
            message="raw JSONC capture failed",
            outcome="failed",
            reason="logging_sink_failed",
            fields={"capture": "raw_model_jsonc"},
        )
        return
    if dedup_key is not None and already_captured_dedup_keys is not None:
        already_captured_dedup_keys.add(dedup_key)


def _parts_text(parts: object) -> str | None:
    if not isinstance(parts, list):
        return None
    texts: list[str] = []
    saw_text = False
    for item in parts:
        if (
            isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ):
            texts.append(item["text"])
            saw_text = True
    return "".join(texts) if saw_text else None


def _strip_jsonc(text: str) -> str:
    """Strip JSONC comments and trailing commas outside strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        char = text[i]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            i += 1
            continue
        if char == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if char == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        out.append(char)
        i += 1
    cleaned = "".join(out)
    result: list[str] = []
    i = 0
    n = len(cleaned)
    in_string = False
    escape = False
    while i < n:
        char = cleaned[i]
        if in_string:
            result.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
            result.append(char)
            i += 1
            continue
        if char == ",":
            j = i + 1
            while j < n and cleaned[j] in " \t\r\n":
                j += 1
            if j < n and cleaned[j] in "}]":
                i += 1
                continue
        result.append(char)
        i += 1
    return "".join(result)


def _skip_ws_comments(buf: str, index: int, final: bool) -> tuple[int, bool]:
    """Skip JSONC whitespace/comments; return ``(index, blocked)``."""
    length = len(buf)
    i = index
    while i < length:
        char = buf[i]
        if char in " \t\r\n":
            i += 1
            continue
        if char == "/":
            if i + 1 >= length:
                return (i, True) if not final else (length, False)
            following = buf[i + 1]
            if following == "/":
                newline = buf.find("\n", i + 2)
                if newline == -1:
                    return (i, True) if not final else (length, False)
                i = newline + 1
                continue
            if following == "*":
                end = buf.find("*/", i + 2)
                if end == -1:
                    return (i, True) if not final else (length, False)
                i = end + 2
                continue
        break
    return i, False
