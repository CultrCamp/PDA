"""Bundled clock MCP: read-only current time and timezone conversion (ADR-025)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pda_mcp.bundled.server import (
    build_tool_spec,
    validate_arguments,
)
from pda_mcp.bundled.time import (
    offset_text,
    parse_aware,
    utc_iso,
    zone,
)
from pda_mcp.transports import TransportUnavailable
from pda_security.tools import Effect


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ClockNowArguments(_StrictModel):
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class ClockConvertArguments(_StrictModel):
    at: str = Field(min_length=1, max_length=64)
    timezone: str = Field(min_length=1, max_length=64)


class ClockTimeResult(_StrictModel):
    utc: str
    local: str
    timezone: str
    offset: str
    offset_seconds: int
    epoch_seconds: int


_WIDGET: dict[str, object] = {
    "widget_id": "clock.time",
    "mode": "template",
    "template": (
        '<section class="pda-clock">'
        "<h3>{{ local }}</h3>"
        "<p>{{ timezone }} ({{ offset }})</p>"
        "<p><small>{{ utc }}</small></p>"
        "</section>"
    ),
    "params_schema": {
        "type": "object",
        "required": ["utc", "local", "timezone", "offset"],
        "properties": {
            "utc": {"type": "string"},
            "local": {"type": "string"},
            "timezone": {"type": "string"},
            "offset": {"type": "string"},
        },
    },
    "placement": "inline",
    "version": 1,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _time_result(instant: datetime, timezone_name: str) -> dict[str, object]:
    tz = zone(timezone_name)
    local = instant.astimezone(tz)
    offset = local.utcoffset()
    if offset is None:
        raise TransportUnavailable("invalid_timezone")
    result = ClockTimeResult(
        utc=utc_iso(instant),
        local=local.isoformat(timespec="seconds"),
        timezone=timezone_name,
        offset=offset_text(offset),
        offset_seconds=int(offset.total_seconds()),
        epoch_seconds=int(instant.timestamp()),
    )
    return result.model_dump(mode="json")


@dataclass(frozen=True)
class ClockServer:
    """Read-only time server; never mutates state or calls external services."""

    timezone: str = "UTC"
    enabled: bool = True
    now: Callable[[], datetime] = field(default=_utc_now)

    def __post_init__(self) -> None:
        try:
            zone(self.timezone)
        except TransportUnavailable:
            raise ValueError("invalid_timezone") from None

    @property
    def name(self) -> str:
        return "pda-clock"

    def list_tools(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [
            build_tool_spec(
                name="clock.now",
                description=(
                    "Return the current UTC time and the local time with UTC "
                    "offset in the user's timezone."
                ),
                effect=Effect.SERVER_READ,
                input_model=ClockNowArguments,
                output_model=ClockTimeResult,
            ),
            build_tool_spec(
                name="clock.convert",
                description=(
                    "Convert an ISO 8601 instant to a target IANA timezone and "
                    "return its UTC time, local time, and offset."
                ),
                effect=Effect.SERVER_READ,
                input_model=ClockConvertArguments,
                output_model=ClockTimeResult,
            ),
        ]

    def list_widgets(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [dict(_WIDGET)]

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, object]:
        if not self.enabled:
            raise TransportUnavailable("integration_disabled")
        if name == "clock.now":
            args = validate_arguments(ClockNowArguments, arguments)
            timezone_name = args.timezone or self.timezone
            instant = self.now()
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=UTC)
            return _time_result(instant.astimezone(UTC), timezone_name)
        if name == "clock.convert":
            args = validate_arguments(ClockConvertArguments, arguments)
            zone(args.timezone)
            instant = parse_aware(args.at)
            return _time_result(instant, args.timezone)
        raise TransportUnavailable("tool_unavailable")


__all__ = [
    "ClockConvertArguments",
    "ClockNowArguments",
    "ClockServer",
    "ClockTimeResult",
]
