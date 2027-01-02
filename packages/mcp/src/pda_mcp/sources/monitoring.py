"""Read-only checks for a single registered monitoring target."""

import asyncio
import os
import re
import secrets
import ssl
import struct
from contextlib import suppress
from ipaddress import IPv4Address
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from pda_logging.metrics import counter as _metric_counter
from pda_logging.metrics import gauge as _metric_gauge
from pda_logging.metrics import summary as _metric_summary

from .config import Target
from .network import request

# Low-cardinality monitoring families (#41): bounded source, state and outcome.
_MONITOR_CHECKS_TOTAL = _metric_counter(
    "pda_monitoring_checks_total",
    "Monitoring target checks by source and outcome.",
)
_MONITOR_CHECK_DURATION_SECONDS = _metric_summary(
    "pda_monitoring_check_duration_seconds",
    "Monitoring target check duration in seconds by source.",
)
_MONITOR_STATES = _metric_gauge(
    "pda_monitoring_states",
    "Latest monitoring alert/container states by source and state.",
)


async def _service(source: str, target: Target) -> dict[str, object]:
    if source == "prometheus":
        response = await request(
            target,
            path="/api/v1/query",
            params={"query": target.options.get("query", "up")},
        )
        response.raise_for_status()
        result = response.json()
        if result["status"] != "success" or result["data"]["resultType"] != "vector":
            raise ValueError("expected instant vector")
        values = [sample["value"][1] for sample in result["data"]["result"]]
        for value in values:
            if not isinstance(value, str) or len(value) > 64:
                raise ValueError("invalid metric")
            float(value)
        return {"values": values}
    if source == "container":
        response = await request(
            target, path="/containers/json", params={"all": "true"}
        )
        allowed = {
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
        }
    else:
        response = await request(target, path="/api/v2/alerts")
        allowed = {"active", "suppressed", "unprocessed"}
    response.raise_for_status()
    items = response.json()
    if not isinstance(items, list):
        raise TypeError("expected status list")
    counts: dict[str, int] = {}
    for item in items:
        state = item["State"] if source == "container" else item["status"]["state"]
        if state not in allowed:
            raise ValueError("unknown state")
        counts[state] = counts.get(state, 0) + 1
    return {"states": counts}


async def monitor(source: str, target: Target) -> dict[str, object]:
    """Run one monitoring check and record bounded-label metrics (#41)."""

    started = monotonic()
    outcome = "ok"
    try:
        result = await _monitor(source, target)
    except Exception:
        outcome = "failed"
        raise
    finally:
        with suppress(Exception):
            _MONITOR_CHECKS_TOTAL.inc({"source": source, "outcome": outcome})
            _MONITOR_CHECK_DURATION_SECONDS.observe(
                {"source": source}, max(0.0, monotonic() - started)
            )
    with suppress(Exception):
        states = result.get("states")
        if isinstance(states, dict):
            for state, count in states.items():
                if isinstance(state, str) and isinstance(count, int):
                    _MONITOR_STATES.set({"source": source, "state": state}, count)
    return result


async def _monitor(source: str, target: Target) -> dict[str, object]:
    endpoint = urlsplit(target.endpoint)
    scheme = endpoint.scheme
    if source == "http":
        return {"status_code": (await request(target)).status_code}
    if source in {"prometheus", "alertmanager", "container"}:
        if scheme != "https" or endpoint.path not in ("", "/") or endpoint.query:
            raise ValueError("expected HTTPS origin")
        return await _service(source, target)
    if (
        (scheme != source and (source, scheme) != ("mqtt", "mqtts"))
        or endpoint.path not in ("", "/")
        or endpoint.query
    ):
        raise ValueError("invalid probe endpoint")
    ports = {"tls": 443, "dns": 53, "mqtt": 1883, "mqtts": 8883}
    if source == "ssh":
        return await _ssh(target, endpoint.port or 22)
    if source == "icmp":
        if endpoint.port is not None:
            raise ValueError("unexpected ICMP port")
        count = "-n" if os.name == "nt" else "-c"
        code, output = await _run("ping", count, "1", target.address)
        if code not in {0, 1}:
            raise ValueError("ping failed")
        if (
            os.name == "nt"
            and ":" not in target.address
            and b"ttl=" not in output.lower()
        ):
            return {"reachable": False}
        return {"reachable": code == 0}
    port = endpoint.port or ports.get(scheme)
    if source not in {"tcp", "tls", "dns", "mqtt"} or not port:
        raise ValueError("unsupported probe or missing port")
    if source == "mqtt":
        topic = target.options.get("topic", "")
        if not re.fullmatch(r"[^#+\x00-\x1f]{1,256}", topic) or topic.startswith(
            "$share/"
        ):
            raise ValueError("invalid status topic")
        if target.token and not target.options.get("username"):
            raise ValueError("missing MQTT username")
    secure = scheme in {"tls", "mqtts"}
    reader, writer = await asyncio.open_connection(
        target.address,
        port,
        ssl=ssl.create_default_context() if secure else None,
        server_hostname=endpoint.hostname if secure else None,
    )
    try:
        if source == "mqtt":
            return await _mqtt(reader, writer, target)
        if source == "dns":
            return await _dns(reader, writer, target.options["name"])
        if source == "tls":
            cert = writer.get_extra_info("ssl_object").getpeercert()
            return {"expires_at": ssl.cert_time_to_seconds(cert["notAfter"])}
        return {"connected": True}
    finally:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            # A TLS shutdown handshake can outlive the tool deadline.
            writer.transport.abort()
        else:
            writer.close()
            await writer.wait_closed()


async def _dns(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, name: str
) -> dict[str, object]:
    """One DNS-over-TCP IN A question. Never connect to returned addresses."""
    labels = name.removesuffix(".").encode("idna").split(b".")
    if any(not re.fullmatch(rb"[A-Za-z0-9_-]{1,63}", label) for label in labels):
        raise ValueError("invalid DNS name")
    question = b"".join(bytes([len(label)]) + label for label in labels) + b"\0\0\1\0\1"
    if len(question) > 259:
        raise ValueError("DNS name too long")
    tx = secrets.randbits(16)
    query = struct.pack("!6H", tx, 0x100, 1, 0, 0, 0) + question
    writer.write(len(query).to_bytes(2) + query)
    await writer.drain()
    size = int.from_bytes(await reader.readexactly(2))
    packet = await reader.readexactly(size)
    ident, flags, questions, answers = struct.unpack_from("!4H", packet)
    pos = 12 + len(question)
    if (
        ident != tx
        or flags & 0xFA0F != 0x8000
        or questions != 1
        or answers > 128
        or packet[12:pos] != question
    ):
        raise ValueError("invalid DNS reply")
    addresses = []
    for _ in range(answers):
        # Skip the RR owner name without following compression pointers.
        while 0 < packet[pos] < 64:
            pos += 1 + packet[pos]
        if packet[pos] and packet[pos] < 192:
            raise ValueError("invalid DNS label")
        pos += 2 if packet[pos] else 1
        kind, cls, _, length = struct.unpack_from("!HHIH", packet, pos)
        pos += 10
        if pos + length > size:
            raise ValueError("truncated record")
        if (kind, cls, length) == (1, 1, 4):
            addresses.append(str(IPv4Address(packet[pos : pos + 4])))
        pos += length
    return {"addresses": addresses}


def _mqtt_string(value: str) -> bytes:
    encoded = value.encode()
    return len(encoded).to_bytes(2) + encoded


def _mqtt_frame(header: int, body: bytes) -> bytes:
    high, low = divmod(len(body), 128)
    if high > 127:
        raise ValueError("oversized MQTT frame")
    length = bytes([low | 128, high]) if high else bytes([low])
    return bytes([header]) + length + body


async def _mqtt(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, target: Target
) -> dict[str, object]:
    """MQTT 3.1.1 clean session, one exact QoS 0 subscription."""
    flags = 2
    payload = _mqtt_string("pda" + secrets.token_hex(8))
    if username := target.options.get("username"):
        flags |= 128
        payload += _mqtt_string(username)
    if target.token:
        flags |= 64
        payload += _mqtt_string(target.token)
    writer.write(_mqtt_frame(0x10, b"\0\4MQTT\4" + bytes([flags, 0, 30]) + payload))
    await writer.drain()
    if await reader.readexactly(4) != b"\x20\2\0\0":
        raise ValueError("MQTT connection refused")
    topic = _mqtt_string(target.options["topic"])
    writer.write(_mqtt_frame(0x82, b"\0\1" + topic + b"\0"))
    await writer.drain()
    # Brokers may deliver the retained status before SUBACK.
    status = None
    acknowledged = False
    for _ in range(2):
        header, size = await reader.readexactly(2)
        if size & 128:
            size = (size & 127) + (await reader.readexactly(1))[0] * 128
        if size > 4096:
            raise ValueError("oversized MQTT frame")
        message = await reader.readexactly(size)
        if header == 0x90 and message == b"\0\1\0":
            acknowledged = True
        elif header in (0x30, 0x31) and message.startswith(topic):
            status = message[len(topic) :].decode()
        else:
            raise ValueError("unexpected MQTT response")
    if not acknowledged or status is None:
        raise ValueError("incomplete MQTT subscription")
    writer.write(b"\xe0\0")
    await writer.drain()
    return {"status": status}


async def _run(*args: str) -> tuple[int, bytes]:
    # The calling tool owns the deadline. Reap the subprocess on timeout or cancellation.
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=4096,
        env={k: os.environ[k] for k in ("SystemRoot", "PATH") if k in os.environ},
    )
    assert proc.stdout
    try:
        try:
            await proc.stdout.readexactly(4097)
        except asyncio.IncompleteReadError as done:
            return await proc.wait(), done.partial
        raise ValueError("probe output too large")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.stdout.read()
            await proc.wait()


async def _ssh(target: Target, port: int) -> dict[str, object]:
    key = target.options.get("identity_file", "")
    hosts = target.options.get("known_hosts", "")
    for path in (key, hosts):
        if (
            not Path(path).is_absolute()
            or not re.fullmatch(r"[\w./:\\ -]+", path)
            or path.startswith(("//", "\\\\"))
        ):
            raise ValueError("invalid SSH credentials path")
    code, output = await _run(
        "ssh",
        "-F",
        "none",
        "-T",
        "-n",
        "-a",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "GlobalKnownHostsFile=none",
        "-o",
        f'UserKnownHostsFile="{Path(hosts).as_posix()}"',
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PreferredAuthentications=publickey",
        "-i",
        key,
        "-p",
        str(port),
        "-l",
        "pda-monitor",
        target.address,
        "cat /proc/uptime",
    )
    match = re.fullmatch(rb"(\d{1,16}\.\d+) \d+\.\d+\s*", output)
    if code or not match:
        raise ValueError("uptime unavailable")
    return {"uptime_seconds": float(match[1])}
