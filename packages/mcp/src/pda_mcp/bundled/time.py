"""Timezone-aware parsing and formatting shared by bundled MCP servers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pda_mcp.transports import TransportUnavailable


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        raise TransportUnavailable("invalid_timezone") from None


def utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def offset_text(value: timedelta) -> str:
    total = int(value.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def parse_aware(value: str, *, code: str = "invalid_time") -> datetime:
    """Parse an ISO datetime that carries an offset; naive values are rejected."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise TransportUnavailable(code) from None
    if parsed.tzinfo is None or parsed.microsecond:
        raise TransportUnavailable(code)
    return parsed.astimezone(UTC)


def parse_local(value: str, zone_name: str) -> tuple[datetime, datetime]:
    """Return (local time with offset, UTC instant) for a schedule timestamp.

    Naive values are interpreted in ``zone_name`` and rejected when the wall
    clock does not exist (for example a DST spring-forward gap).
    """
    tz = zone(zone_name)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise TransportUnavailable("invalid_time") from None
    if parsed.microsecond:
        raise TransportUnavailable("invalid_time")
    if parsed.tzinfo is None:
        local = parsed.replace(tzinfo=tz)
        roundtrip = local.astimezone(UTC).astimezone(tz)
        if roundtrip.replace(tzinfo=None) != parsed:
            raise TransportUnavailable("invalid_local_time")
    else:
        local = parsed.astimezone(tz)
    return local, local.astimezone(UTC)


__all__ = ["offset_text", "parse_aware", "parse_local", "utc_iso", "zone"]
