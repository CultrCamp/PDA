import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pda_mcp.sources.config import Target
from pda_mcp.sources.monitoring import monitor


def target(endpoint: str, **options: str) -> Target:
    return Target(
        endpoint=endpoint, address="192.0.2.1", timeout=1.0, token=None, options=options
    )


def test_tcp_checks_the_registered_address_only():
    writer = MagicMock(wait_closed=AsyncMock())
    with patch("asyncio.open_connection", return_value=(None, writer)) as connect:
        assert asyncio.run(monitor("tcp", target("tcp://node.example:25"))) == {
            "connected": True
        }
    assert connect.call_args.args == ("192.0.2.1", 25)
    writer.close.assert_called_once()


def test_tls_verifies_the_original_hostname_and_reports_certificate_expiry():
    writer = MagicMock(wait_closed=AsyncMock())
    writer.get_extra_info.return_value.getpeercert.return_value = {
        "notAfter": "Jan  1 00:00:00 2030 GMT"
    }
    with patch("asyncio.open_connection", return_value=(None, writer)) as connect:
        result = asyncio.run(monitor("tls", target("tls://node.example")))
    assert connect.call_args.kwargs["server_hostname"] == "node.example"
    assert connect.call_args.kwargs["ssl"].check_hostname
    assert result == {"expires_at": 1893456000}


def test_dns_checks_a_records_from_the_registered_resolver():
    writer = MagicMock(wait_closed=AsyncMock(), drain=AsyncMock())
    answer = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\xc0\x00\x02\x02"

    async def read(n):
        query = writer.write.call_args.args[0][2:]
        response = (
            query[:2]
            + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
            + query[12:]
            + answer
        )
        return len(response).to_bytes(2) if n == 2 else response

    reader = MagicMock(readexactly=AsyncMock(side_effect=read))
    with patch("asyncio.open_connection", return_value=(reader, writer)):
        assert asyncio.run(
            monitor("dns", target("dns://resolver", name="host.test"))
        ) == {"addresses": ["192.0.2.2"]}


def test_mqtt_only_subscribes_to_one_status_topic():
    writer = MagicMock(wait_closed=AsyncMock(), drain=AsyncMock())

    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"\x20\x02\x00\x00\x90\x03\x00\x01\x00\x31\x0c\x00\x04nodeonline"
        )
        reader.feed_eof()
        with patch("asyncio.open_connection", return_value=(reader, writer)):
            return await monitor("mqtt", target("mqtt://broker", topic="node"))

    assert asyncio.run(run()) == {"status": "online"}
    assert [c.args[0][0] for c in writer.write.call_args_list] == [0x10, 0x82, 0xE0]
    with (
        patch("asyncio.open_connection", side_effect=AssertionError),
        pytest.raises(ValueError),
    ):
        asyncio.run(monitor("mqtt", target("mqtt://broker", topic="node/#")))


def test_monitor_timeout_reaps_an_unresponsive_process():
    from pda_mcp.sources.server import SourceServer
    from pda_mcp.transports import TransportTimeout

    async def run():
        reader = asyncio.StreamReader()
        proc = MagicMock(stdout=reader, wait=AsyncMock(), returncode=None)
        proc.kill.side_effect = reader.feed_eof
        server = SourceServer(
            source="icmp",
            resource="node",
            target=target("icmp://node").model_copy(update={"timeout": 0.025}),
        )
        with (
            patch("asyncio.create_subprocess_exec", return_value=proc),
            pytest.raises(TransportTimeout),
        ):
            await server.call_tool("icmp.read", {"resource": "node"})
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()

    asyncio.run(run())


def test_mqtt_timeout_aborts_a_stalled_connection():
    from pda_mcp.sources.server import SourceServer
    from pda_mcp.transports import TransportTimeout

    async def run():
        reader = asyncio.StreamReader()
        writer = MagicMock(wait_closed=AsyncMock(), drain=AsyncMock())
        server = SourceServer(
            source="mqtt",
            resource="node",
            target=target("mqtt://broker", topic="node").model_copy(
                update={"timeout": 0.025}
            ),
        )
        with (
            patch("asyncio.open_connection", return_value=(reader, writer)),
            pytest.raises(TransportTimeout),
        ):
            await server.call_tool("mqtt.read", {"resource": "node"})
        writer.transport.abort.assert_called_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("source", "path", "data", "expected"),
    [
        ("http", "/health", {"secret": 1}, {"status_code": 200}),
        (
            "container",
            "/containers/json?all=true",
            [{"State": "running", "Env": "secret"}],
            {"states": {"running": 1}},
        ),
        (
            "prometheus",
            "/api/v1/query?query=up",
            {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": {"key": "secret"}, "value": [1, "1"]}],
                },
            },
            {"values": ["1"]},
        ),
        (
            "alertmanager",
            "/api/v2/alerts",
            [{"status": {"state": "active"}, "labels": {"key": "secret"}}],
            {"states": {"active": 1}},
        ),
    ],
)
def test_http_monitors_expose_only_status(source, path, data, expected):
    import httpx2

    async def send(self, req):
        assert req.method == "GET"
        assert str(req.url) == "https://192.0.2.1" + path
        return httpx2.Response(200, json=data)

    endpoint = "https://node.example" + ("/health" if source == "http" else "")
    with patch.object(httpx2.AsyncHTTPTransport, "handle_async_request", send):
        assert asyncio.run(monitor(source, target(endpoint))) == expected


@pytest.mark.parametrize("source", ["icmp", "ssh"])
def test_fixed_read_only_executables(source, tmp_path):
    options = {}
    if source == "ssh":
        options = {
            "identity_file": str(tmp_path / "key"),
            "known_hosts": str(tmp_path / "hosts"),
        }

    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(b"123.45 1234.56\n" if source == "ssh" else b"Reply TTL=32")
        reader.feed_eof()
        proc = MagicMock(stdout=reader, wait=AsyncMock(return_value=0), returncode=0)
        with patch("asyncio.create_subprocess_exec", return_value=proc) as start:
            result = await monitor(
                source, target(source + "://node.example", **options)
            )
        args = start.call_args.args
        assert "192.0.2.1" in args
        assert "node.example" not in args
        if source == "ssh":
            assert args[-1] == "cat /proc/uptime"
            assert "StrictHostKeyChecking=yes" in args
            assert "ClearAllForwardings=yes" in args
            assert result == {"uptime_seconds": 123.45}
        else:
            assert result == {"reachable": True}

    asyncio.run(run())


def test_ssh_denies_configuration_injection_before_launch(tmp_path):
    with (
        patch("asyncio.create_subprocess_exec", side_effect=AssertionError),
        pytest.raises(ValueError),
    ):
        asyncio.run(
            monitor(
                "ssh",
                target(
                    "ssh://node",
                    identity_file=str(tmp_path / "key"),
                    known_hosts=str(tmp_path / "known") + "\nProxyCommand x",
                ),
            )
        )


def test_oversized_process_output_kills_the_probe():
    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(b"x" * 4097)
        reader.feed_eof()
        proc = MagicMock(stdout=reader, wait=AsyncMock(), returncode=None)
        with (
            patch("asyncio.create_subprocess_exec", return_value=proc),
            pytest.raises(ValueError, match="too large"),
        ):
            await monitor("icmp", target("icmp://node"))
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()

    asyncio.run(run())


def test_mqtt_accepts_a_status_delivered_before_the_subscription_ack():
    writer = MagicMock(wait_closed=AsyncMock(), drain=AsyncMock())

    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"\x20\x02\x00\x00\x31\x0c\x00\x04nodeonline\x90\x03\x00\x01\x00"
        )
        reader.feed_eof()
        with patch("asyncio.open_connection", return_value=(reader, writer)):
            return await monitor("mqtt", target("mqtt://broker", topic="node"))

    assert asyncio.run(run()) == {"status": "online"}
