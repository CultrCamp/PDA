"""Fixed-resource productivity and owner-shared knowledge tools."""

import asyncio
import json
import re
import ssl
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from .config import Target
from .network import request

_FIELDS = ("id", "kind", "title", "at", "repeat")
ACTIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "mail": {"read": ("uid",), "search": ("query",)},
    "weather": {"current": ()},
    "home": {"state": (), "control": ("state",)},
    "knowledge": {"search": ("query",)},
    "search": {"search": ("query",)},
    "schedule": {
        "read": ("id",),
        "create": _FIELDS,
        "update": _FIELDS,
        "delete": ("id",),
    },
    "document": {
        "read": ("name",),
        "create": ("name", "text"),
        "update": ("name", "text"),
        "delete": ("name",),
    },
}
WRITES = frozenset(
    (s, a)
    for s, actions in ACTIONS.items()
    for a in actions
    if a in {"create", "update", "delete", "control"}
)


def _fold(line: str) -> str:
    parts = []
    size = 0
    for char in line:
        length = len(char.encode())
        if size + length > 75:
            parts.append("\r\n ")
            size = 1
        parts.append(char)
        size += length
    return "".join(parts)


def _calendar(args: dict[str, str]) -> str:
    kind, repeat = args["kind"], args["repeat"]
    if kind not in {"event", "vtodo", "reminder"} or repeat not in {
        "none",
        "daily",
        "weekly",
        "monthly",
    }:
        raise ValueError("invalid_schedule")
    start = datetime.fromisoformat(args["at"])
    if (
        start.tzinfo is None
        or start.microsecond
        or re.search(r"[\x00-\x1f\x7f]", args["title"])
    ):
        raise ValueError("invalid_schedule")
    component = "VTODO" if kind == "vtodo" else "VEVENT"
    title = re.sub(r"([\\,;])", r"\\\1", args["title"])
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//PDA//Schedule//EN",
        f"BEGIN:{component}",
        f"UID:{args['id']}",
        f"DTSTAMP:{datetime.now(UTC):%Y%m%dT%H%M%SZ}",
        f"DTSTART:{start.astimezone(UTC):%Y%m%dT%H%M%SZ}",
        f"SUMMARY:{title}",
    ]
    if repeat != "none":
        lines.append(f"RRULE:FREQ={repeat.upper()}")
    if kind == "reminder":
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:PT0S",
                f"DESCRIPTION:{title}",
                "END:VALARM",
            ]
        )
    lines.extend([f"END:{component}", "END:VCALENDAR", ""])
    return "\r\n".join(map(_fold, lines))


def _filename(source: str, args: dict[str, str]) -> str:
    calendar = source == "schedule"
    if calendar:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", args["id"]):
            raise ValueError("invalid_id")
        name = args["id"] + ".ics"
    else:
        name = args["name"]
        if not re.fullmatch(r"[\w-][\w -]{0,99}\.(txt|md)", name):
            raise ValueError("invalid_document")
    return name


async def _dav(
    target: Target, source: str, action: str, args: dict[str, str]
) -> dict[str, object]:
    calendar = source == "schedule"
    name = _filename(source, args)
    path = urlsplit(target.endpoint).path.rstrip("/") + "/" + quote(name)
    if action == "read":
        response = await request(target, path=path)
        if response.status_code != 200:
            raise ValueError("dav_read_failed")
        return {"name": name, "text": response.content.decode("utf-8")}
    headers = {"If-None-Match" if action == "create" else "If-Match": "*"}
    body = None
    if action != "delete":
        body = (_calendar(args) if calendar else args["text"]).encode()
        headers["Content-Type"] = (
            "text/calendar" if calendar else "text/plain"
        ) + "; charset=utf-8"
    response = await request(
        target,
        "DELETE" if action == "delete" else "PUT",
        path=path,
        headers=headers,
        body=body,
    )
    if response.status_code not in ({201} if action == "create" else {200, 204}):
        raise ValueError("dav_write_failed")
    return {"name": name, "action": action}


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("invalid_text")
    return value


async def _json(target: Target, params: dict[str, str]) -> dict:
    response = await request(target, params=params)
    if response.status_code != 200 or not isinstance(payload := response.json(), dict):
        raise ValueError("invalid_response")
    return payload


async def _search(target: Target, source: str, query: str) -> dict[str, object]:
    params = {"q": query}
    if source == "knowledge":
        collection = target.options.get("collection", "")
        if not re.fullmatch(r"[\w-]{1,100}", collection):
            raise ValueError("knowledge_scope")
        params.update(collection=collection, scope="owner_shared")
    else:
        params["format"] = "json"
    rows = (await _json(target, params)).get("results")
    if not isinstance(rows, list):
        raise TypeError("invalid_results")
    if source == "knowledge":
        return knowledge_results(rows, collection)
    results = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            raise TypeError("invalid_result")
        url = _text(row.get("url"))
        parts = urlsplit(url)
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and parts.username is None
        ):
            results.append(
                {
                    "title": _text(row.get("title")),
                    "url": url,
                    "snippet": _text(row.get("content", "")),
                }
            )
    return {"results": results}


def knowledge_results(rows: object, collection: str) -> dict[str, object]:
    if not isinstance(rows, list):
        raise TypeError("invalid_results")
    results = []
    for row in rows[:10]:
        if (
            not isinstance(row, dict)
            or row.get("collection") != collection
            or row.get("scope") != "owner_shared"
            or row.get("character_id") is not None
        ):
            raise ValueError("knowledge_scope")
        results.append({key: _text(row.get(key)) for key in ("id", "title", "snippet")})
    return {"results": results}


def _requested_state(target: Target, args: dict[str, str]) -> str:
    state = args["state"]
    if state not in {"on", "off"} or state not in target.options.get(
        "states", ""
    ).split(","):
        raise ValueError("state_denied")
    return state


def validate_fields(name: str, target: Target, fields: dict[str, str]) -> None:
    source, _, action = name.partition(".")
    if source in {"schedule", "document"}:
        _filename(source, fields)
        if source == "schedule" and action in {"create", "update"}:
            _calendar(fields)
    if name == "home.control":
        _requested_state(target, fields)
    if name == "mail.read":
        _uid(fields["uid"])


async def _home(target: Target, action: str, args: dict[str, str]) -> dict[str, object]:
    entity = target.options.get("entity", "")
    if not re.fullmatch(r"(light|switch)\.[a-z0-9_]{1,100}", entity):
        raise ValueError("device_denied")
    if action == "state":
        response = await request(target, path="/api/states/" + entity)
        if (
            response.status_code != 200
            or not isinstance(data := response.json(), dict)
            or data.get("entity_id") != entity
        ):
            raise ValueError("invalid_device")
        return {"entity": entity, "state": _text(data.get("state"))}
    state = _requested_state(target, args)
    domain = entity.partition(".")[0]
    response = await request(
        target,
        "POST",
        path=f"/api/services/{domain}/turn_{state}",
        body=json.dumps({"entity_id": entity}).encode(),
        headers={"Content-Type": "application/json"},
    )
    if response.status_code != 200 or not isinstance(response.json(), list):
        raise ValueError("control_failed")
    return {"entity": entity, "requested": state}


async def _weather(target: Target) -> dict[str, object]:
    params = {"current": "temperature_2m,weather_code"}
    for key, bound in (("latitude", 90), ("longitude", 180)):
        number = float(target.options.get(key, "nan"))
        if not -bound <= number <= bound:
            raise ValueError("invalid_coordinates")
        params[key] = str(number)
    current = (await _json(target, params)).get("current")
    if not isinstance(current, dict) or type(current.get("weather_code")) is not int:
        raise ValueError("invalid_weather")
    temperature = current.get("temperature_2m")
    if type(temperature) not in {int, float} or not -150 <= temperature <= 150:
        raise ValueError("invalid_temperature")
    return {
        "time": _text(current.get("time")),
        "temperature_2m": temperature,
        "weather_code": current["weather_code"],
    }


def _quoted(value: str) -> bytes:
    if not re.fullmatch(r"[ -~]{1,8192}", value):
        raise ValueError("invalid_login")
    return b'"' + value.replace("\\", "\\\\").replace('"', '\\"').encode() + b'"'


def _uid(uid: str) -> None:
    if not re.fullmatch("[1-9][0-9]{0,9}", uid) or int(uid) > 4294967295:
        raise ValueError("invalid_uid")


async def _mail(target: Target, action: str, args: dict[str, str]) -> dict[str, object]:
    url = urlsplit(target.endpoint)
    if target.options.get("read") != "true" or not target.token or not url.hostname:
        raise ValueError("mail_read_denied")
    login = (
        b"LOGIN "
        + _quoted(target.options.get("username", ""))
        + b" "
        + _quoted(target.token)
    )
    if action == "read":
        uid = args["uid"]
        _uid(uid)
        command = f"UID FETCH {uid} (UID BODY.PEEK[]<0.16384>)".encode()
    else:
        query = args["query"].encode()
        if not 1 <= len(query) <= 1024 or any(c < 32 for c in query):
            raise ValueError("invalid_query")
        command = b"UID SEARCH CHARSET UTF-8 TEXT {%d}" % len(query)
    reader, writer = await asyncio.open_connection(
        target.address,
        url.port or 993,
        ssl=ssl.create_default_context(),
        server_hostname=url.hostname,
        limit=65536,
    )
    remaining = 262144

    async def line() -> bytes:
        nonlocal remaining
        value = await reader.readuntil(b"\r\n")
        remaining -= len(value)
        if remaining < 0 or value.startswith(b"* BYE"):
            raise ValueError("mail_response_error")
        return value[:-2]

    try:
        if not (await line()).startswith(b"* OK"):
            raise ValueError("mail_greeting_failed")
        result: dict[str, object] | None = None
        for tag, cmd in ((b"A1", login), (b"A2", b"EXAMINE INBOX"), (b"A3", command)):
            writer.write(tag + b" " + cmd + b"\r\n")
            await writer.drain()
            if tag == b"A3" and action == "search":
                if not (await line()).startswith(b"+"):
                    raise ValueError("mail_search_failed")
                writer.write(query + b"\r\n")
                await writer.drain()
            while True:
                row = await line()
                if row.startswith(tag + b" "):
                    if row.split()[1:2] != [b"OK"]:
                        raise ValueError("mail_command_failed")
                    break
                if not row.startswith(b"* "):
                    raise ValueError("mail_protocol_error")
                if tag != b"A3":
                    continue
                if action == "search" and row.split()[:2] == [b"*", b"SEARCH"]:
                    ids = row.split()[2:]
                    if any(not re.fullmatch(rb"[1-9][0-9]{0,9}", i) for i in ids):
                        raise ValueError("invalid_uid")
                    result = {"uids": [i.decode() for i in ids[-20:]]}
                elif action == "read" and row.endswith(b"}"):
                    match = re.fullmatch(
                        rb"\* \d+ FETCH \((?:UID (\d+) )?BODY\[\]<0> \{(\d{1,5})\}",
                        row,
                        re.IGNORECASE,
                    )
                    if (
                        not match
                        or (length := int(match[2])) > 16384
                        or result is not None
                    ):
                        raise ValueError("invalid_fetch")
                    content = await reader.readexactly(length)
                    tail = await line()
                    if (match[1], tail) not in {
                        (uid.encode(), b")"),
                        (None, b" UID " + uid.encode() + b")"),
                    }:
                        raise ValueError("mail_uid_mismatch")
                    result = {"uid": uid, "text": content.decode("utf-8", "replace")}
        if result is None:
            raise ValueError("mail_result_missing")
        return result
    finally:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            writer.transport.abort()
        else:
            writer.close()
            await writer.wait_closed()


async def execute(
    source: str, target: Target, action: str, arguments: dict[str, str]
) -> dict[str, object]:
    required = ACTIONS.get(source, {}).get(action)
    if (
        required is None
        or set(arguments) != set(required)
        or urlsplit(target.endpoint).scheme
        != ("imaps" if source == "mail" else "https")
    ):
        raise ValueError("invalid_productivity_request")
    if source in {"schedule", "document"}:
        return await _dav(target, source, action, arguments)
    if source in {"search", "knowledge"}:
        return await _search(target, source, arguments["query"])
    if source == "home":
        return await _home(target, action, arguments)
    if source == "weather":
        return await _weather(target)
    if source == "mail":
        async with asyncio.timeout(target.timeout):
            return await _mail(target, action, arguments)
    raise ValueError("invalid_source")
