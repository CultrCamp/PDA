"""Bundled schedule MCP: events, VTODOs and reminders on local resources (ADR-025)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from pydantic import Field, ValidationError

from pda_mcp.bundled.server import StrictModel, build_tool_spec, validate_arguments
from pda_mcp.bundled.time import parse_aware, parse_local, utc_iso, zone
from pda_mcp.model import canonical_hash
from pda_mcp.transports import TransportUnavailable
from pda_security.tools import Effect

type ScheduleKind = Literal["event", "vtodo", "reminder"]
type ScheduleRepeat = Literal["none", "daily", "weekly", "monthly"]

_RESOURCE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ITEM_FIELDS = (
    "id",
    "kind",
    "title",
    "at",
    "at_utc",
    "timezone",
    "repeat",
    "created_at",
    "updated_at",
)
_MAX_LIST_ITEMS = 100


class ScheduleItem(StrictModel):
    id: str
    kind: ScheduleKind
    title: str
    at: str
    at_utc: str
    timezone: str
    repeat: ScheduleRepeat
    created_at: str
    updated_at: str


class ScheduleListArguments(StrictModel):
    resource: str = Field(min_length=1, max_length=64)
    kind: ScheduleKind | None = None
    from_at: str | None = Field(default=None, min_length=1, max_length=64)
    to_at: str | None = Field(default=None, min_length=1, max_length=64)


class ScheduleReadArguments(StrictModel):
    resource: str = Field(min_length=1, max_length=64)
    id: str = Field(min_length=1, max_length=64)


class ScheduleCreateArguments(StrictModel):
    resource: str = Field(min_length=1, max_length=64)
    kind: ScheduleKind
    title: str = Field(min_length=1, max_length=200)
    at: str = Field(min_length=1, max_length=64)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    repeat: ScheduleRepeat = "none"
    id: str | None = Field(default=None, min_length=1, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class ScheduleUpdateArguments(StrictModel):
    resource: str = Field(min_length=1, max_length=64)
    id: str = Field(min_length=1, max_length=64)
    kind: ScheduleKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    at: str | None = Field(default=None, min_length=1, max_length=64)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    repeat: ScheduleRepeat | None = None


class ScheduleDeleteArguments(StrictModel):
    resource: str = Field(min_length=1, max_length=64)
    id: str = Field(min_length=1, max_length=64)


class ScheduleListResult(StrictModel):
    resource: str
    items: list[ScheduleItem]
    truncated: bool = False


class ScheduleReadResult(StrictModel):
    resource: str
    item: ScheduleItem


class ScheduleCreateResult(StrictModel):
    resource: str
    item: ScheduleItem
    created: bool


class ScheduleUpdateResult(StrictModel):
    resource: str
    item: ScheduleItem


class ScheduleDeleteResult(StrictModel):
    resource: str
    id: str
    deleted: bool


class ScheduleStore(Protocol):
    def load(self, resource: str) -> list[dict[str, object]]: ...

    def save(self, resource: str, items: list[dict[str, object]]) -> None: ...


class MemoryScheduleStore:
    """Isolated in-memory store used by tests and synthetic fixtures."""

    def __init__(self) -> None:
        self._items: dict[str, list[dict[str, object]]] = {}

    def load(self, resource: str) -> list[dict[str, object]]:
        return [dict(item) for item in self._items.get(resource, [])]

    def save(self, resource: str, items: list[dict[str, object]]) -> None:
        self._items[resource] = [dict(item) for item in items]


class JsonScheduleStore:
    """Local JSON file per configured resource; no external credentials or calls."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._lock = threading.RLock()

    def _path(self, resource: str) -> Path:
        if not _RESOURCE_PATTERN.fullmatch(resource):
            raise TransportUnavailable("resource_scope_denied")
        return self.directory / f"{resource}.json"

    def load(self, resource: str) -> list[dict[str, object]]:
        with self._lock:
            path = self._path(resource)
            if not path.exists():
                return []
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                raise TransportUnavailable("storage_invalid") from None
            if (
                not isinstance(payload, dict)
                or payload.get("version") != 1
                or payload.get("resource") != resource
                or not isinstance(payload.get("items"), list)
            ):
                raise TransportUnavailable("storage_invalid")
            items = payload["items"]
            if any(not isinstance(item, dict) for item in items):
                raise TransportUnavailable("storage_invalid")
            return [dict(item) for item in items]

    def save(self, resource: str, items: list[dict[str, object]]) -> None:
        with self._lock:
            path = self._path(resource)
            temporary: Path | None = None
            try:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                if os.name != "nt":
                    os.chmod(self.directory, 0o700)
                fd, temporary_name = tempfile.mkstemp(
                    prefix=f".{path.name}.", suffix=".tmp", dir=self.directory
                )
                temporary = Path(temporary_name)
                try:
                    handle = os.fdopen(fd, "w", encoding="utf-8")
                except BaseException:
                    os.close(fd)
                    raise
                with handle:
                    json.dump(
                        {"version": 1, "resource": resource, "items": items},
                        handle,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                if os.name != "nt":
                    os.chmod(temporary, 0o600)
                os.replace(temporary, path)
                temporary = None
                if os.name != "nt":
                    os.chmod(path, 0o600)
            except OSError:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise TransportUnavailable("storage_unavailable") from None
            except BaseException:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise


_WIDGET: dict[str, object] = {
    "widget_id": "schedule.items",
    "mode": "template",
    "template": (
        '<section class="pda-schedule">'
        "<h3>{{ resource }}</h3>"
        "{% if items %}<ul>"
        "{% for item in items %}"
        "<li><strong>{{ item['title'] }}</strong> "
        "<span>{{ item['kind'] }}</span> "
        "<time>{{ item['at'] }}</time>"
        "{% if item['repeat'] != 'none' %} ({{ item['repeat'] }}){% endif %}"
        "</li>"
        "{% endfor %}</ul>"
        "{% else %}<p>일정이 없습니다.</p>{% endif %}"
        "</section>"
    ),
    "params_schema": {
        "type": "object",
        "required": ["resource", "items"],
        "properties": {
            "resource": {"type": "string"},
            "items": {"type": "array"},
        },
    },
    "version": 1,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_item(raw: Mapping[str, object]) -> ScheduleItem:
    try:
        return ScheduleItem.model_validate({key: raw.get(key) for key in _ITEM_FIELDS})
    except ValidationError:
        raise TransportUnavailable("storage_invalid") from None


def _validate_fields(
    kind: str,
    title: str,
    at: str,
    timezone_name: str,
    repeat: str,
) -> tuple[str, str, str, str]:
    clean_title = title.strip()
    if not clean_title or _CONTROL.search(clean_title):
        raise TransportUnavailable("invalid_title")
    local, utc = parse_local(at, timezone_name)
    local_text = local.isoformat(timespec="seconds")
    utc_text = utc_iso(utc)
    return (
        clean_title,
        local_text,
        utc_text,
        canonical_hash(
            {
                "kind": kind,
                "title": clean_title,
                "at": local_text,
                "at_utc": utc_text,
                "timezone": timezone_name,
                "repeat": repeat,
            }
        ),
    )


@dataclass(frozen=True)
class ScheduleServer:
    """Resource-scoped schedule CRUD; never performs date arithmetic or network I/O."""

    store: ScheduleStore
    resources: tuple[str, ...] = ("default",)
    enabled: bool = True
    timezone: str = "UTC"
    now: Callable[[], datetime] = field(default=_utc_now)

    def __post_init__(self) -> None:
        if (
            not self.resources
            or len(set(self.resources)) != len(self.resources)
            or any(
                not _RESOURCE_PATTERN.fullmatch(resource) for resource in self.resources
            )
        ):
            raise ValueError("invalid_resources")
        try:
            zone(self.timezone)
        except TransportUnavailable:
            raise ValueError("invalid_timezone") from None

    @property
    def name(self) -> str:
        return "pda-schedule"

    def list_tools(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [
            build_tool_spec(
                name="schedule.list",
                description=(
                    "List schedule items (events, VTODOs, reminders) in one "
                    "configured resource, optionally filtered by kind or time range."
                ),
                effect=Effect.CALENDAR_READ,
                input_model=ScheduleListArguments,
                output_model=ScheduleListResult,
            ),
            build_tool_spec(
                name="schedule.read",
                description="Read one schedule item by ID from a configured resource.",
                effect=Effect.CALENDAR_READ,
                input_model=ScheduleReadArguments,
                output_model=ScheduleReadResult,
            ),
            build_tool_spec(
                name="schedule.create",
                description=(
                    "Create an event, VTODO, or reminder in a configured resource. "
                    "The timestamp is interpreted in the supplied IANA timezone, "
                    "or in the server's default timezone when omitted."
                ),
                effect=Effect.CALENDAR_WRITE,
                input_model=ScheduleCreateArguments,
                output_model=ScheduleCreateResult,
            ),
            build_tool_spec(
                name="schedule.update",
                description=(
                    "Update an existing event, VTODO, or reminder in a configured "
                    "resource and revalidate its timezone and repeat rule. The "
                    "stored timezone is preserved unless a new IANA timezone is "
                    "supplied."
                ),
                effect=Effect.CALENDAR_WRITE,
                input_model=ScheduleUpdateArguments,
                output_model=ScheduleUpdateResult,
            ),
            build_tool_spec(
                name="schedule.delete",
                description="Delete an event, VTODO, or reminder from a configured resource.",
                effect=Effect.CALENDAR_WRITE,
                input_model=ScheduleDeleteArguments,
                output_model=ScheduleDeleteResult,
            ),
        ]

    def list_widgets(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [dict(_WIDGET)]

    def _check_resource(self, resource: str) -> None:
        if resource not in self.resources:
            raise TransportUnavailable("resource_scope_denied")

    def _load(self, resource: str) -> list[dict[str, object]]:
        raw = self.store.load(resource)
        if not isinstance(raw, list):
            raise TransportUnavailable("storage_invalid")
        items: list[dict[str, object]] = []
        for entry in raw:
            if not isinstance(entry, Mapping):
                raise TransportUnavailable("storage_invalid")
            item = dict(entry)
            _as_item(item)
            items.append(item)
        return items

    def _now_text(self) -> str:
        current = self.now()
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        return utc_iso(current.astimezone(UTC))

    def _list(self, args: ScheduleListArguments) -> dict[str, object]:
        self._check_resource(args.resource)
        start = parse_aware(args.from_at) if args.from_at is not None else None
        end = parse_aware(args.to_at) if args.to_at is not None else None
        if start is not None and end is not None and start > end:
            raise TransportUnavailable("invalid_range")
        selected: list[dict[str, object]] = []
        for item in self._load(args.resource):
            if args.kind is not None and item.get("kind") != args.kind:
                continue
            instant = parse_aware(cast(str, item["at_utc"]))
            if start is not None and instant < start:
                continue
            if end is not None and instant > end:
                continue
            selected.append(item)
        selected.sort(key=lambda item: (str(item["at_utc"]), str(item["id"])))
        truncated = len(selected) > _MAX_LIST_ITEMS
        result = ScheduleListResult(
            resource=args.resource,
            items=[_as_item(item) for item in selected[:_MAX_LIST_ITEMS]],
            truncated=truncated,
        )
        return result.model_dump(mode="json")

    def _read(self, args: ScheduleReadArguments) -> dict[str, object]:
        self._check_resource(args.resource)
        for item in self._load(args.resource):
            if item.get("id") == args.id:
                return ScheduleReadResult(
                    resource=args.resource, item=_as_item(item)
                ).model_dump(mode="json")
        raise TransportUnavailable("item_not_found")

    def _create(self, args: ScheduleCreateArguments) -> dict[str, object]:
        self._check_resource(args.resource)
        timezone_name = args.timezone or self.timezone
        title, local_text, utc_text, request_hash = _validate_fields(
            args.kind, args.title, args.at, timezone_name, args.repeat
        )
        if args.id is not None:
            if not _ID_PATTERN.fullmatch(args.id):
                raise TransportUnavailable("invalid_id")
            item_id = args.id
        else:
            item_id = uuid4().hex
        key = args.idempotency_key
        if key is not None and not _KEY_PATTERN.fullmatch(key):
            raise TransportUnavailable("invalid_idempotency_key")
        items = self._load(args.resource)
        if key is not None:
            for existing in items:
                if existing.get("idempotency_key") == key:
                    if existing.get("request_hash") != request_hash:
                        raise TransportUnavailable("idempotency_conflict")
                    return ScheduleCreateResult(
                        resource=args.resource,
                        item=_as_item(existing),
                        created=False,
                    ).model_dump(mode="json")
        if any(item.get("id") == item_id for item in items):
            raise TransportUnavailable("duplicate_id")
        now = self._now_text()
        item: dict[str, object] = {
            "id": item_id,
            "kind": args.kind,
            "title": title,
            "at": local_text,
            "at_utc": utc_text,
            "timezone": timezone_name,
            "repeat": args.repeat,
            "created_at": now,
            "updated_at": now,
        }
        if key is not None:
            item["idempotency_key"] = key
            item["request_hash"] = request_hash
        items.append(item)
        self.store.save(args.resource, items)
        return ScheduleCreateResult(
            resource=args.resource, item=_as_item(item), created=True
        ).model_dump(mode="json")

    def _update(self, args: ScheduleUpdateArguments) -> dict[str, object]:
        self._check_resource(args.resource)
        if all(
            value is None
            for value in (args.kind, args.title, args.at, args.timezone, args.repeat)
        ):
            raise TransportUnavailable("invalid_arguments")
        items = self._load(args.resource)
        index = next(
            (i for i, item in enumerate(items) if item.get("id") == args.id), None
        )
        if index is None:
            raise TransportUnavailable("item_not_found")
        existing = items[index]
        kind = args.kind if args.kind is not None else cast(str, existing["kind"])
        title = args.title if args.title is not None else cast(str, existing["title"])
        timezone_name = (
            args.timezone
            if args.timezone is not None
            else cast(str, existing["timezone"])
        )
        at = args.at if args.at is not None else cast(str, existing["at"])
        repeat = (
            args.repeat if args.repeat is not None else cast(str, existing["repeat"])
        )
        clean_title, local_text, utc_text, request_hash = _validate_fields(
            kind, title, at, timezone_name, repeat
        )
        updated = dict(existing)
        updated.update(
            {
                "kind": kind,
                "title": clean_title,
                "at": local_text,
                "at_utc": utc_text,
                "timezone": timezone_name,
                "repeat": repeat,
                "updated_at": self._now_text(),
            }
        )
        if "idempotency_key" in updated:
            updated["request_hash"] = request_hash
        items[index] = updated
        self.store.save(args.resource, items)
        return ScheduleUpdateResult(
            resource=args.resource, item=_as_item(updated)
        ).model_dump(mode="json")

    def _delete(self, args: ScheduleDeleteArguments) -> dict[str, object]:
        self._check_resource(args.resource)
        items = self._load(args.resource)
        index = next(
            (i for i, item in enumerate(items) if item.get("id") == args.id), None
        )
        if index is None:
            raise TransportUnavailable("item_not_found")
        items.pop(index)
        self.store.save(args.resource, items)
        return ScheduleDeleteResult(
            resource=args.resource, id=args.id, deleted=True
        ).model_dump(mode="json")

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, object]:
        if not self.enabled:
            raise TransportUnavailable("integration_disabled")
        if name == "schedule.list":
            return self._list(validate_arguments(ScheduleListArguments, arguments))
        if name == "schedule.read":
            return self._read(validate_arguments(ScheduleReadArguments, arguments))
        if name == "schedule.create":
            return self._create(validate_arguments(ScheduleCreateArguments, arguments))
        if name == "schedule.update":
            return self._update(validate_arguments(ScheduleUpdateArguments, arguments))
        if name == "schedule.delete":
            return self._delete(validate_arguments(ScheduleDeleteArguments, arguments))
        raise TransportUnavailable("tool_unavailable")


__all__ = [
    "JsonScheduleStore",
    "MemoryScheduleStore",
    "ScheduleCreateArguments",
    "ScheduleDeleteArguments",
    "ScheduleItem",
    "ScheduleListArguments",
    "ScheduleReadArguments",
    "ScheduleServer",
    "ScheduleStore",
    "ScheduleUpdateArguments",
]
