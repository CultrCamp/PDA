"""Validate untrusted successful source results without coercing fields."""

import math
import re
from ipaddress import IPv4Address
from urllib.parse import urlsplit

from pydantic import JsonValue, TypeAdapter

_STATUS = TypeAdapter(str | dict[str, JsonValue] | list[JsonValue])
_STATES = {
    "container.read": {
        "created",
        "restarting",
        "running",
        "removing",
        "paused",
        "exited",
        "dead",
        "configured",
        "stopped",
        "initialized",
    },
    "alertmanager.read": {"active", "suppressed", "unprocessed"},
}


def _uid(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(re.fullmatch("[1-9][0-9]{0,9}", value))
        and int(value) <= 4294967295
    )


def _row(source: str, row: object) -> bool:
    key = "id" if source == "knowledge" else "url"
    if (
        not isinstance(row, dict)
        or row.keys() != {key, "title", "snippet"}
        or not all(isinstance(v, str) for v in row.values())
    ):
        return False
    if key == "id":
        return True
    url = urlsplit(row[key])
    return (
        url.scheme in {"http", "https"} and bool(url.hostname) and url.username is None
    )


def _valid(name: str, data: dict[str, object]) -> bool:
    source, _, action = name.partition(".")
    if source in {"document", "schedule"}:
        pattern = (
            r"[\w-][\w -]{0,99}\.(txt|md)"
            if source == "document"
            else r"[a-zA-Z0-9_-]{1,100}\.ics"
        )
        filename = data.get("name")
        if not isinstance(filename, str) or not re.fullmatch(pattern, filename):
            return False
        if action == "read":
            return data.keys() == {"name", "text"} and isinstance(data["text"], str)
        return action in {"create", "update", "delete"} and data == {
            "name": filename,
            "action": action,
        }
    if name in {"home.state", "home.control"}:
        entity = data.get("entity")
        if not isinstance(entity, str) or not re.fullmatch(
            r"(light|switch)\.[a-z0-9_]{1,100}", entity
        ):
            return False
        if action == "state":
            return data.keys() == {"entity", "state"} and isinstance(data["state"], str)
        return data.keys() == {"entity", "requested"} and data["requested"] in (
            "on",
            "off",
        )
    if name == "mail.read":
        return (
            data.keys() == {"uid", "text"}
            and _uid(data["uid"])
            and isinstance(data["text"], str)
        )
    if name == "weather.current":
        temp = data.get("temperature_2m")
        return (
            data.keys() == {"time", "temperature_2m", "weather_code"}
            and isinstance(data["time"], str)
            and type(data["weather_code"]) is int
            and (type(temp) is int or type(temp) is float)
            and -150 <= temp <= 150
        )
    if len(data) != 1:
        return False
    key, value = next(iter(data.items()))
    match name, key:
        case "http.read", "status_code":
            return type(value) is int and 100 <= value <= 599
        case "tls.read", "expires_at":
            return type(value) is int
        case "tcp.read", "connected":
            return value is True
        case "icmp.read", "reachable":
            return isinstance(value, bool)
        case "ssh.read", "uptime_seconds":
            return type(value) is float and math.isfinite(value) and value >= 0
        case "dns.read", "addresses":
            return isinstance(value, list) and all(
                isinstance(ip, str) and IPv4Address(ip) for ip in value
            )
        case "mqtt.read", "status":
            _STATUS.validate_python(value, strict=True)
            return True
        case "prometheus.read", "values":
            if not isinstance(value, list):
                return False
            for sample in value:
                if not isinstance(sample, str) or len(sample) > 64:
                    return False
                float(sample)
            return True
        case _, "states" if name in _STATES:
            return (
                isinstance(value, dict)
                and value.keys() <= _STATES[name]
                and all(type(n) is int and n > 0 for n in value.values())
            )
        case "mail.search", "uids":
            return (
                isinstance(value, list) and len(value) <= 20 and all(map(_uid, value))
            )
        case "knowledge.search" | "search.search", "results":
            return (
                isinstance(value, list)
                and len(value) <= 10
                and all(_row(source, row) for row in value)
            )
        case _:
            return False


def validate_result(name: str, data: dict[str, object]) -> None:
    try:
        if isinstance(data, dict) and _valid(name, data):
            return
    except ValueError:
        pass
    raise ValueError("invalid_source_result")
