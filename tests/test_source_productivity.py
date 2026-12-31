import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from pda_mcp.sources.productivity import Target, execute


def call(source, action, arguments, response, **options):
    target = Target(
        endpoint="https://example.org/base/", address="192.0.2.2", options=options
    )
    with patch(
        "pda_mcp.sources.productivity.request", new=AsyncMock(return_value=response)
    ) as http:
        result = asyncio.run(execute(source, target, action, arguments))
        return result, http.await_args


def test_schedule_creates_utc_recurring_reminder_without_overwriting():
    args = {
        "id": "notice",
        "kind": "reminder",
        "title": "물, 마시기",
        "at": "2026-12-31T09:00:00+09:00",
        "repeat": "daily",
    }
    _, sent = call("schedule", "create", args, httpx2.Response(201))
    assert sent.kwargs["headers"]["If-None-Match"] == "*"
    assert sent.kwargs["path"] == "/base/notice.ics"
    data = sent.kwargs["body"].decode()
    assert "BEGIN:VALARM\r\n" in data
    assert "DTSTART:20261231T000000Z" in data
    assert "RRULE:FREQ=DAILY" in data
    assert r"SUMMARY:물\, 마시기" in data


@pytest.mark.parametrize("name", ["../secret.txt", "foo%2fbar.md", "file.html"])
def test_document_rejects_paths_and_active_extensions(name):
    with pytest.raises(ValueError, match="invalid_document"):
        call("document", "delete", {"name": name}, httpx2.Response(204))


def test_knowledge_scopes_both_request_and_results():
    item = {
        "collection": "work",
        "scope": "owner_shared",
        "title": "Guide",
        "snippet": "Setup",
        "id": "a",
    }
    results, sent = call(
        "knowledge",
        "search",
        {"query": "how"},
        httpx2.Response(200, json={"results": [item]}),
        collection="work",
    )
    assert sent.kwargs["params"] == {
        "q": "how",
        "collection": "work",
        "scope": "owner_shared",
    }
    assert results == {"results": [{"id": "a", "title": "Guide", "snippet": "Setup"}]}
    for changed in ({"scope": "character"}, {"collection": "private"}):
        with pytest.raises(ValueError, match="knowledge_scope"):
            call(
                "knowledge",
                "search",
                {"query": "how"},
                httpx2.Response(200, json={"results": [item | changed]}),
                collection="work",
            )


def test_home_only_controls_configured_state_and_device():
    options = {"entity": "light.desk", "states": "off"}
    _, sent = call(
        "home", "control", {"state": "off"}, httpx2.Response(200, json=[]), **options
    )
    assert sent.kwargs["path"] == "/api/services/light/turn_off"
    assert json.loads(sent.kwargs["body"]) == {"entity_id": "light.desk"}
    with pytest.raises(ValueError, match="state_denied"):
        call(
            "home", "control", {"state": "on"}, httpx2.Response(200, json=[]), **options
        )


def test_weather_rejects_nonfinite_coordinates():
    with pytest.raises(ValueError, match="coordinates"):
        call(
            "weather",
            "current",
            {},
            httpx2.Response(200),
            latitude="nan",
            longitude="10",
        )


def test_mail_fetch_is_pinned_readonly_and_never_marks_seen():
    from unittest.mock import MagicMock

    async def fetch():
        target = Target(
            endpoint="imaps://mail.example.org",
            address="192.0.2.2",
            token="demo",
            options={"username": "user", "read": "true"},
        )
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"* OK hello\r\nA1 OK logged in\r\nA2 OK examined\r\n* 1 FETCH (UID 42 BODY[]<0> {5}\r\nhello)\r\nA3 OK fetched\r\n"
        )
        reader.feed_eof()
        writer = MagicMock(spec=asyncio.StreamWriter)
        with patch(
            "asyncio.open_connection", new=AsyncMock(return_value=(reader, writer))
        ) as connection:
            result = await execute("mail", target, "read", {"uid": "42"})
        assert result == {"uid": "42", "text": "hello"}
        assert connection.await_args is not None
        assert connection.await_args.args[0] == "192.0.2.2"
        assert connection.await_args.kwargs["server_hostname"] == "mail.example.org"
        lines = [c.args[0] for c in writer.write.call_args_list]
        assert b"A2 EXAMINE INBOX\r\n" in lines
        assert b"A3 UID FETCH 42 (UID BODY.PEEK[]<0.16384>)\r\n" in lines

    asyncio.run(fetch())


def test_search_only_returns_web_citations():
    response = httpx2.Response(
        200,
        json={
            "results": [
                {"url": "javascript:alert(1)"},
                {
                    "url": "https://example.org/doc",
                    "content": "extract",
                    "title": "Guide",
                    "unused": "drop",
                },
            ]
        },
    )
    result, sent = call("search", "search", {"query": "q&a"}, response)
    assert sent.kwargs["params"] == {"q": "q&a", "format": "json"}
    assert result == {
        "results": [
            {"url": "https://example.org/doc", "snippet": "extract", "title": "Guide"}
        ]
    }


@pytest.mark.parametrize("kind,component", [("event", "VEVENT"), ("vtodo", "VTODO")])
def test_schedule_update_requires_existing_resource_and_explicit_zone(kind, component):
    args = {
        "id": "task",
        "kind": kind,
        "title": "한글" * 60,
        "at": "2026-12-31T09:00:00Z",
        "repeat": "none",
    }
    _, sent = call("schedule", "update", args, httpx2.Response(204))
    assert sent.kwargs["headers"]["If-Match"] == "*"
    data = sent.kwargs["body"]
    assert f"BEGIN:{component}\r\n".encode() in data
    assert all(len(line) <= 75 for line in data.split(b"\r\n"))
    for change in (
        {"title": "bad\r\nEND:VEVENT"},
        {"at": "2026-12-31"},
        {"repeat": "unbounded"},
    ):
        with pytest.raises(ValueError):
            call("schedule", "update", args | change, httpx2.Response(204))


def test_dav_update_fails_when_resource_disappears():
    with pytest.raises(ValueError, match="dav_write_failed"):
        call(
            "document",
            "update",
            {"name": "plan.txt", "text": "a"},
            httpx2.Response(412),
        )


@pytest.mark.parametrize(
    "options,uid",
    [({"username": "test"}, "1"), ({"username": "test", "read": "true"}, "1:*")],
)
def test_mail_permission_and_uid_are_checked_before_login(options, uid):
    target = Target(
        endpoint="imaps://mail.example.org",
        address="192.0.2.2",
        token="demo",
        options=options,
    )
    with pytest.raises(ValueError, match="mail_read_denied|invalid_uid"):
        asyncio.run(execute("mail", target, "read", {"uid": uid}))


def test_mail_search_uses_utf8_literal_and_returns_uids():
    from unittest.mock import MagicMock

    async def search():
        target = Target(
            endpoint="imaps://mail.example.org",
            address="192.0.2.2",
            token="demo",
            options={"username": "user", "read": "true"},
        )
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"* OK ready\r\nA1 OK login\r\nA2 OK inbox\r\n+ ready\r\n* SEARCH 42 45\r\nA3 OK done\r\n"
        )
        reader.feed_eof()
        writer = MagicMock(spec=asyncio.StreamWriter)
        with patch(
            "asyncio.open_connection", new=AsyncMock(return_value=(reader, writer))
        ):
            result = await execute("mail", target, "search", {"query": "문의"})
        assert result == {"uids": ["42", "45"]}
        lines = [c.args[0] for c in writer.write.call_args_list]
        assert lines[-2:] == [
            b"A3 UID SEARCH CHARSET UTF-8 TEXT {6}\r\n",
            "문의\r\n".encode(),
        ]

    asyncio.run(search())


def test_weather_uses_only_the_configured_location_and_current_conditions():
    current = {"time": "2026-12-25T00:00", "temperature_2m": -4.5, "weather_code": 0}
    result, sent = call(
        "weather",
        "current",
        {},
        httpx2.Response(200, json={"current": current, "extra": "ignore"}),
        latitude="37.5",
        longitude="127",
    )
    assert result == current
    assert sent.kwargs["params"] == {
        "latitude": "37.5",
        "longitude": "127.0",
        "current": "temperature_2m,weather_code",
    }


def test_document_read_and_create_stay_within_the_collection():
    result, sent = call(
        "document", "read", {"name": "Plan 1.txt"}, httpx2.Response(200, text="draft")
    )
    assert result == {"name": "Plan 1.txt", "text": "draft"}
    assert sent.kwargs["path"] == "/base/Plan%201.txt"
    result, sent = call(
        "document", "create", {"name": "Plan.md", "text": "draft"}, httpx2.Response(201)
    )
    assert result == {"name": "Plan.md", "action": "create"}
    assert sent.kwargs["headers"]["If-None-Match"] == "*"
    assert sent.kwargs["path"] == "/base/Plan.md"
