"""Bundled calendar MCP: timezone-aware date arithmetic independent of schedules."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from pydantic import Field, StringConstraints

from pda_mcp.bundled.server import StrictModel, build_tool_spec, validate_arguments
from pda_mcp.bundled.time import zone
from pda_mcp.transports import TransportUnavailable
from pda_security.tools import Effect

type DateText = Annotated[
    str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$", min_length=10, max_length=10)
]

_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


class CalendarTodayArguments(StrictModel):
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class CalendarAddDaysArguments(StrictModel):
    date: DateText
    days: int = Field(ge=-3_650_000, le=3_650_000)


class CalendarWeekdayArguments(StrictModel):
    date: DateText


class CalendarDdayArguments(StrictModel):
    target: DateText
    base: DateText | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class CalendarDateFields(StrictModel):
    date: str
    weekday: int
    weekday_name: str


class CalendarTodayResult(CalendarDateFields):
    timezone: str


class CalendarAddDaysResult(CalendarDateFields):
    base_date: str
    days: int


class CalendarWeekdayResult(CalendarDateFields):
    pass


class CalendarDdayResult(CalendarDateFields):
    base_date: str
    days: int
    label: str


_WIDGET: dict[str, object] = {
    "widget_id": "calendar.date",
    "mode": "template",
    "template": (
        '<section class="pda-calendar">'
        "<h3>{{ date }}</h3>"
        "<p>{{ weekday_name }}</p>"
        "{% if label is defined %}<p><strong>{{ label }}</strong></p>{% endif %}"
        "{% if timezone is defined %}<p>{{ timezone }}</p>{% endif %}"
        "</section>"
    ),
    "params_schema": {
        "type": "object",
        "required": ["date", "weekday_name"],
        "properties": {
            "date": {"type": "string"},
            "weekday_name": {"type": "string"},
            "label": {"type": "string"},
            "timezone": {"type": "string"},
        },
    },
    "placement": "inline",
    "version": 1,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise TransportUnavailable("invalid_date") from None


def _date_fields(value: date) -> CalendarDateFields:
    weekday = value.isoweekday()
    return CalendarDateFields(
        date=value.isoformat(),
        weekday=weekday,
        weekday_name=_WEEKDAYS[weekday - 1],
    )


def _today(now: datetime, timezone_name: str) -> date:
    tz = zone(timezone_name)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(tz).date()


@dataclass(frozen=True)
class CalendarServer:
    """Read-only date arithmetic; never reads or mutates schedule data."""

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
        return "pda-calendar"

    def list_tools(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [
            build_tool_spec(
                name="calendar.today",
                description=(
                    "Return today's date, ISO weekday, and weekday name in the "
                    "user's timezone or the provided IANA timezone."
                ),
                effect=Effect.SERVER_READ,
                input_model=CalendarTodayArguments,
                output_model=CalendarTodayResult,
            ),
            build_tool_spec(
                name="calendar.add_days",
                description=(
                    "Add N days (negative to subtract) to a YYYY-MM-DD date, "
                    "handling month, year, and leap-day boundaries."
                ),
                effect=Effect.SERVER_READ,
                input_model=CalendarAddDaysArguments,
                output_model=CalendarAddDaysResult,
            ),
            build_tool_spec(
                name="calendar.weekday",
                description=(
                    "Return the ISO weekday (1=Monday..7=Sunday) and weekday "
                    "name for a YYYY-MM-DD date."
                ),
                effect=Effect.SERVER_READ,
                input_model=CalendarWeekdayArguments,
                output_model=CalendarWeekdayResult,
            ),
            build_tool_spec(
                name="calendar.d_day",
                description=(
                    "Compute the signed day count and D-day label from a base "
                    "date (default today in the user's timezone) to a target date."
                ),
                effect=Effect.SERVER_READ,
                input_model=CalendarDdayArguments,
                output_model=CalendarDdayResult,
            ),
        ]

    def list_widgets(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [dict(_WIDGET)]

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, object]:
        if not self.enabled:
            raise TransportUnavailable("integration_disabled")
        if name == "calendar.today":
            args = validate_arguments(CalendarTodayArguments, arguments)
            timezone_name = args.timezone or self.timezone
            today = _today(self.now(), timezone_name)
            return CalendarTodayResult(
                **_date_fields(today).model_dump(), timezone=timezone_name
            ).model_dump(mode="json")
        if name == "calendar.add_days":
            args = validate_arguments(CalendarAddDaysArguments, arguments)
            base = _parse_date(args.date)
            try:
                target = base + timedelta(days=args.days)
            except OverflowError:
                raise TransportUnavailable("date_out_of_range") from None
            return CalendarAddDaysResult(
                **_date_fields(target).model_dump(),
                base_date=base.isoformat(),
                days=args.days,
            ).model_dump(mode="json")
        if name == "calendar.weekday":
            args = validate_arguments(CalendarWeekdayArguments, arguments)
            return CalendarWeekdayResult(
                **_date_fields(_parse_date(args.date)).model_dump()
            ).model_dump(mode="json")
        if name == "calendar.d_day":
            args = validate_arguments(CalendarDdayArguments, arguments)
            target = _parse_date(args.target)
            if args.timezone is not None:
                zone(args.timezone)
            if args.base is not None:
                base = _parse_date(args.base)
            else:
                base = _today(self.now(), args.timezone or self.timezone)
            days = (target - base).days
            if days > 0:
                label = f"D-{days}"
            elif days < 0:
                label = f"D+{-days}"
            else:
                label = "D-Day"
            return CalendarDdayResult(
                **_date_fields(target).model_dump(),
                base_date=base.isoformat(),
                days=days,
                label=label,
            ).model_dump(mode="json")
        raise TransportUnavailable("tool_unavailable")


__all__ = [
    "CalendarAddDaysArguments",
    "CalendarDdayArguments",
    "CalendarServer",
    "CalendarTodayArguments",
    "CalendarWeekdayArguments",
]
