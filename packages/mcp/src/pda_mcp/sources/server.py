"""One configured resource and one tool namespace per MCP process."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx2
from pydantic import TypeAdapter

from pda_mcp.model import Identifier, canonical_hash
from pda_mcp.transports import TransportTimeout, TransportUnavailable
from pda_security.tools import Effect

from .config import Target
from .monitoring import monitor
from .productivity import ACTIONS, WRITES, execute

MONITORS = frozenset(
    {
        "http",
        "tls",
        "dns",
        "tcp",
        "icmp",
        "mqtt",
        "prometheus",
        "alertmanager",
        "ssh",
        "container",
    }
)

_READ = {
    "schedule": Effect.CALENDAR_READ,
    "mail": Effect.EMAIL_READ,
    "document": Effect.DOCUMENT_READ,
    "home": Effect.SMART_HOME_READ,
    "knowledge": Effect.KNOWLEDGE_READ,
    "search": Effect.WEB_SEARCH,
    "weather": Effect.WEATHER_READ,
}
_WRITE = {
    "schedule": Effect.CALENDAR_WRITE,
    "document": Effect.DOCUMENT_WRITE,
    "home": Effect.SMART_HOME_WRITE,
}


def tool_fields(name: str) -> tuple[str, ...]:
    source, _, action = name.partition(".")
    if source in MONITORS and action == "read":
        return ()
    if action not in ACTIONS.get(source, {}):
        raise ValueError("unknown_tool")
    return ACTIONS[source][action]


def tool_effect(name: str) -> Effect:
    tool_fields(name)
    source, _, action = name.partition(".")
    if source in MONITORS:
        return Effect.SERVER_READ
    return (_WRITE if (source, action) in WRITES else _READ)[source]


type Fetch = Callable[[str, Target, str, dict[str, str]], Awaitable[dict[str, object]]]


async def fetch_source(
    source: str, target: Target, action: str, fields: dict[str, str]
) -> dict[str, object]:
    if source in MONITORS:
        return await monitor(source, target)
    return await execute(source, target, action, fields)


_SECRET = re.compile(
    r"(?i)authorization|cookie|password|secret|token|api[-_]?key|session[-_]?id|sso"
)
_INLINE = re.compile(
    r"""(?i)\b(?:bearer\s+|(?:authorization|cookie|password|secret|(?:access[-_]?|refresh[-_]?)?token|api[-_]?key|session[-_]?id|sso)["']?\s*[:=]\s*)[^\r\n]+"""
)


def _redact(value: object, token: str | None) -> object:
    if isinstance(value, dict):
        return {
            key: _redact(item, token)
            for key, item in value.items()
            if not _SECRET.search(key) and not (token and token in key)
        }
    if isinstance(value, list):
        return [_redact(item, token) for item in value]
    if isinstance(value, str):
        clean = value.replace(token, "[redacted]") if token else value
        return _INLINE.sub("[redacted]", clean)
    return value


def _monitor_data(source: str, data: dict[str, object]) -> dict[str, object]:
    """Inspect structured status messages before removing credential fields."""
    status = data.get("status")
    if (
        source == "mqtt"
        and isinstance(status, str)
        and status.lstrip().startswith(("{", "["))
    ):
        return {**data, "status": json.loads(status)}
    return data


@dataclass(frozen=True, kw_only=True)
class SourceServer:
    source: str
    resource: str
    target: Target
    enabled: bool = True
    writable: bool = False
    fetch: Fetch = fetch_source

    def __post_init__(self) -> None:
        TypeAdapter(Identifier).validate_python(self.resource)
        if not self.target.address and self.source != "knowledge":
            raise ValueError("invalid_local_source")
        if self.source not in MONITORS and self.source not in ACTIONS:
            raise ValueError("unknown_source")
        if self.writable and self.source not in _WRITE:
            raise ValueError("read_only_source")

    @property
    def revision(self) -> str:
        return canonical_hash(
            {
                "resource": self.resource,
                "source": self.source,
                "enabled": self.enabled,
                "writable": self.writable,
                "target": self.target.model_dump(),
            }
        )

    def _actions(self) -> dict[str, tuple[str, ...]]:
        if not self.enabled:
            return {}
        return {
            self.source + "." + action: fields
            for action, fields in ACTIONS.get(self.source, {"read": ()}).items()
            if self.writable or (self.source, action) not in WRITES
        }

    async def list_tools(self) -> list[dict[str, object]]:
        tools: list[dict[str, object]] = []
        for name, fields in self._actions().items():
            properties = {
                field: {"type": "string", "minLength": 1, "maxLength": 8192}
                for field in fields
            }
            schema = {
                "type": "object",
                "required": ["resource", *fields],
                "additionalProperties": False,
                "properties": {
                    "resource": {"type": "string", "const": self.resource},
                    **properties,
                },
            }
            tools.append(
                {
                    "name": name,
                    "description": f"{name} ({self.resource})",
                    "inputSchema": schema,
                    "schema_hash": canonical_hash(schema),
                }
            )
        return tools

    async def list_widgets(self) -> list[dict[str, object]]:
        if not self.enabled:
            return []
        return [
            {
                "widget_id": self.source + ".result",
                "mode": "template",
                "template": (
                    "{% macro show(value) %}"
                    "{% if value.keys is defined %}<dl>"
                    "{% for field in value %}"
                    "<dt>{{ field }}</dt><dd>{{ show(value[field]) }}</dd>"
                    "{% endfor %}</dl>"
                    "{% elif value is iterable and value is not string %}<ul>"
                    "{% for item in value %}<li>{{ show(item) }}</li>{% endfor %}</ul>"
                    "{% else %}{{ value }}{% endif %}{% endmacro %}"
                    "<section><h3>" + self.source + " · {{ resource }}</h3>"
                    "{{ show(data) }}</section>"
                ),
                "params_schema": {
                    "type": "object",
                    "required": ["resource", "data"],
                    "properties": {
                        "resource": {"const": self.resource},
                        "data": {"type": "object"},
                    },
                },
            }
        ]

    def validate(self, name: str, arguments: Mapping[str, Any]) -> dict[str, str]:
        fields = self._actions().get(name)
        if fields is None or arguments.get("resource") != self.resource:
            raise TransportUnavailable("source_scope_denied")
        if set(arguments) != {"resource", *fields} or any(
            not isinstance(arg, str) or not 1 <= len(arg) <= 8192
            for arg in arguments.values()
        ):
            raise TransportUnavailable("invalid_source_arguments")
        return {key: arguments[key] for key in fields}

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        if "_pda_revision" in arguments:
            arguments = dict(arguments)
            if arguments.pop("_pda_revision") != self.revision:
                raise TransportUnavailable("source_changed")
        fields = self.validate(name, arguments)
        try:
            async with asyncio.timeout(self.target.timeout) as deadline:
                data = await self.fetch(
                    self.source,
                    self.target,
                    name.split(".", 1)[1],
                    fields,
                )
            if deadline.expired():
                raise TimeoutError
            result: dict[str, object] = {
                "source": self.source,
                "resource": self.resource,
                "data": _redact(_monitor_data(self.source, data), self.target.token),
            }
            if (
                not isinstance(data, dict)
                or len(json.dumps(result, allow_nan=False, ensure_ascii=False).encode())
                > 32768
            ):
                raise ValueError("invalid_result")
            return result
        except TimeoutError, httpx2.TimeoutException:
            raise TransportTimeout("source_timeout") from None
        except Exception:  # noqa: BLE001 - normalize remote protocol failures at the MCP boundary.
            # Never pass raw remote errors (credentials, private text) to MCP or audit.
            raise TransportUnavailable("source_failed") from None
