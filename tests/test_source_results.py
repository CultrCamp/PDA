import pytest

from pda_mcp.sources.results import validate_result


def test_http_requires_only_an_integer_status_code() -> None:
    validate_result("http.read", {"status_code": 503})
    for data in ({"status_code": True}, {"status_code": 200, "extra": "x"}, {}):
        with pytest.raises(ValueError):
            validate_result("http.read", dict(data))


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("tls.read", {"expires_at": 1842345678}),
        ("tcp.read", {"connected": True}),
        ("icmp.read", {"reachable": False}),
        ("dns.read", {"addresses": ["192.0.2.1"]}),
        ("mqtt.read", {"status": "ready"}),
        ("mqtt.read", {"status": {"samples": [1]}}),
        ("mqtt.read", {"status": [True]}),
        ("ssh.read", {"uptime_seconds": 1.5}),
        ("prometheus.read", {"values": ["1"]}),
        ("container.read", {"states": {"running": 2}}),
        ("alertmanager.read", {"states": {"active": 1}}),
        ("home.state", {"entity": "light.room", "state": "unknown"}),
        ("home.control", {"entity": "light.room", "requested": "on"}),
        ("mail.read", {"uid": "12", "text": "message"}),
        ("mail.search", {"uids": ["2"]}),
        ("schedule.read", {"name": "work.ics", "text": "event"}),
        ("document.create", {"name": "work.md", "action": "create"}),
        ("knowledge.search", {"results": [{"id": "1", "title": "x", "snippet": ""}]}),
        (
            "search.search",
            {"results": [{"url": "https://example.org", "title": "x", "snippet": ""}]},
        ),
        ("weather.current", {"time": "12:00", "temperature_2m": 12, "weather_code": 0}),
    ],
)
def test_only_declared_result_fields_are_accepted(
    name: str, data: dict[str, object]
) -> None:
    validate_result(name, data)
    with pytest.raises(ValueError):
        validate_result(name, {**data, "extra": "x"})


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("unknown.read", {}),
        ("mail.search", {"uids": [1]}),
        ("document.create", {"name": "work.md", "action": "delete"}),
        (
            "knowledge.search",
            {"results": [{"id": "1", "title": "x", "snippet": "", "extra": 1}]},
        ),
        ("container.read", {"states": {"running": True}}),
        ("alertmanager.read", {"states": {"running": 1}}),
        (
            "weather.current",
            {"time": "12:00", "temperature_2m": True, "weather_code": 0},
        ),
        ("mqtt.read", {"status": 1}),
    ],
)
def test_malformed_results_fail_closed(name: str, data: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        validate_result(name, data)
