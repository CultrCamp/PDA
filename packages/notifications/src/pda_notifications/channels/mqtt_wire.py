"""Pure asyncio MQTT 3.1.1 wire codec (CONNECT/CONNACK/PUBLISH/PUBACK/DISCONNECT)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

PACKET_CONNECT = 1
PACKET_CONNACK = 2
PACKET_PUBLISH = 3
PACKET_PUBACK = 4
PACKET_DISCONNECT = 14

MAX_REMAINING_LENGTH = 268_435_455
DEFAULT_MAX_PACKET_SIZE = 1_048_576
PROTOCOL_LEVEL_3_1_1 = 4


class MqttProtocolError(ValueError):
    """Malformed MQTT packet or invalid codec input."""


@dataclass(frozen=True, slots=True)
class MqttPacket:
    packet_type: int
    flags: int
    payload: bytes


def encode_remaining_length(length: int) -> bytes:
    if length < 0 or length > MAX_REMAINING_LENGTH:
        raise MqttProtocolError("remaining length out of range")
    encoded = bytearray()
    value = length
    while True:
        byte = value % 128
        value //= 128
        if value > 0:
            byte |= 0x80
        encoded.append(byte)
        if value == 0:
            break
    return bytes(encoded)


def decode_remaining_length(data: bytes, offset: int = 0) -> tuple[int, int]:
    multiplier = 1
    value = 0
    position = offset
    for _ in range(4):
        if position >= len(data):
            raise MqttProtocolError("truncated remaining length")
        byte = data[position]
        position += 1
        value += (byte & 0x7F) * multiplier
        if byte & 0x80 == 0:
            return value, position
        multiplier *= 128
    raise MqttProtocolError("malformed remaining length")


def encode_utf8_string(value: str) -> bytes:
    if "\x00" in value:
        raise MqttProtocolError("MQTT string must not contain NUL")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise MqttProtocolError("MQTT string is not valid UTF-8") from None
    if len(encoded) > 65535:
        raise MqttProtocolError("MQTT string is too long")
    return len(encoded).to_bytes(2, "big") + encoded


def decode_utf8_string(data: bytes, offset: int = 0) -> tuple[str, int]:
    if offset + 2 > len(data):
        raise MqttProtocolError("truncated MQTT string length")
    length = int.from_bytes(data[offset : offset + 2], "big")
    start = offset + 2
    end = start + length
    if end > len(data):
        raise MqttProtocolError("truncated MQTT string")
    try:
        value = data[start:end].decode("utf-8")
    except UnicodeDecodeError:
        raise MqttProtocolError("invalid MQTT UTF-8 string") from None
    if "\x00" in value:
        raise MqttProtocolError("MQTT string must not contain NUL")
    return value, end


def _encode_binary(data: bytes) -> bytes:
    if len(data) > 65535:
        raise MqttProtocolError("MQTT binary field is too long")
    return len(data).to_bytes(2, "big") + data


def encode_connect(
    *,
    client_id: str,
    username: str | None = None,
    password: str | None = None,
    keepalive: int = 30,
    clean_session: bool = True,
) -> bytes:
    if not client_id:
        raise MqttProtocolError("client_id is required")
    if not 0 <= keepalive <= 65535:
        raise MqttProtocolError("keepalive out of range")
    if password is not None and username is None:
        raise MqttProtocolError("password requires username")
    flags = 0
    if clean_session:
        flags |= 0x02
    if username is not None:
        flags |= 0x80
    if password is not None:
        flags |= 0x40
    variable_header = (
        encode_utf8_string("MQTT")
        + bytes([PROTOCOL_LEVEL_3_1_1, flags])
        + keepalive.to_bytes(2, "big")
    )
    payload = bytearray(encode_utf8_string(client_id))
    if username is not None:
        payload.extend(encode_utf8_string(username))
    if password is not None:
        payload.extend(_encode_binary(password.encode("utf-8")))
    body = variable_header + bytes(payload)
    return bytes([PACKET_CONNECT << 4]) + encode_remaining_length(len(body)) + body


def encode_publish(
    *,
    topic: str,
    payload: bytes,
    qos: int = 0,
    retain: bool = False,
    packet_id: int | None = None,
    dup: bool = False,
) -> bytes:
    if qos not in {0, 1}:
        raise MqttProtocolError("only QoS 0 and QoS 1 are supported")
    if not topic:
        raise MqttProtocolError("topic is required")
    if "+" in topic or "#" in topic:
        raise MqttProtocolError("publish topic must not contain wildcards")
    if qos == 0:
        if packet_id is not None:
            raise MqttProtocolError("packet_id is not allowed for QoS 0")
    else:
        if packet_id is None or not 1 <= packet_id <= 65535:
            raise MqttProtocolError("packet_id is required for QoS 1")
    first_byte = (
        (PACKET_PUBLISH << 4)
        | (0x08 if dup else 0)
        | (qos << 1)
        | (0x01 if retain else 0)
    )
    variable_header = bytearray(encode_utf8_string(topic))
    if qos == 1 and packet_id is not None:
        variable_header.extend(packet_id.to_bytes(2, "big"))
    body = bytes(variable_header) + payload
    return bytes([first_byte]) + encode_remaining_length(len(body)) + body


def decode_publish(
    packet: MqttPacket,
) -> tuple[str, bytes, int | None, int, bool, bool]:
    """Decode a PUBLISH packet into (topic, payload, packet_id, qos, retain, dup)."""
    if packet.packet_type != PACKET_PUBLISH:
        raise MqttProtocolError("packet is not PUBLISH")
    qos = (packet.flags >> 1) & 0x03
    if qos not in {0, 1}:
        raise MqttProtocolError("unsupported publish QoS")
    retain = bool(packet.flags & 0x01)
    dup = bool(packet.flags & 0x08)
    topic, offset = decode_utf8_string(packet.payload, 0)
    packet_id: int | None = None
    if qos == 1:
        if offset + 2 > len(packet.payload):
            raise MqttProtocolError("truncated PUBLISH packet_id")
        packet_id = int.from_bytes(packet.payload[offset : offset + 2], "big")
        if packet_id == 0:
            raise MqttProtocolError("invalid PUBLISH packet_id")
        offset += 2
    return topic, packet.payload[offset:], packet_id, qos, retain, dup


def encode_puback(packet_id: int) -> bytes:
    if not 1 <= packet_id <= 65535:
        raise MqttProtocolError("packet_id out of range")
    return bytes([PACKET_PUBACK << 4, 0x02]) + packet_id.to_bytes(2, "big")


def decode_puback(payload: bytes) -> int:
    if len(payload) != 2:
        raise MqttProtocolError("malformed PUBACK")
    packet_id = int.from_bytes(payload, "big")
    if packet_id == 0:
        raise MqttProtocolError("invalid PUBACK packet_id")
    return packet_id


def encode_disconnect() -> bytes:
    return bytes([PACKET_DISCONNECT << 4, 0x00])


def decode_connack(payload: bytes) -> tuple[bool, int]:
    if len(payload) != 2:
        raise MqttProtocolError("malformed CONNACK")
    if payload[0] & 0xFE:
        raise MqttProtocolError("invalid CONNACK acknowledge flags")
    return bool(payload[0] & 0x01), payload[1]


async def read_packet(
    reader: asyncio.StreamReader,
    *,
    max_packet_size: int = DEFAULT_MAX_PACKET_SIZE,
) -> MqttPacket:
    first = await reader.readexactly(1)
    header = first[0]
    multiplier = 1
    remaining = 0
    for index in range(4):
        byte = (await reader.readexactly(1))[0]
        remaining += (byte & 0x7F) * multiplier
        if remaining > max_packet_size:
            raise MqttProtocolError("packet exceeds maximum size")
        if byte & 0x80 == 0:
            break
        multiplier *= 128
        if index == 3:
            raise MqttProtocolError("malformed remaining length")
    else:
        raise MqttProtocolError("malformed remaining length")
    payload = await reader.readexactly(remaining) if remaining else b""
    return MqttPacket(
        packet_type=header >> 4,
        flags=header & 0x0F,
        payload=payload,
    )


async def write_packet(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(data)
    await writer.drain()


__all__ = [
    "DEFAULT_MAX_PACKET_SIZE",
    "MAX_REMAINING_LENGTH",
    "PACKET_CONNACK",
    "PACKET_CONNECT",
    "PACKET_DISCONNECT",
    "PACKET_PUBACK",
    "PACKET_PUBLISH",
    "MqttPacket",
    "MqttProtocolError",
    "decode_connack",
    "decode_puback",
    "decode_publish",
    "decode_remaining_length",
    "decode_utf8_string",
    "encode_connect",
    "encode_disconnect",
    "encode_puback",
    "encode_publish",
    "encode_remaining_length",
    "encode_utf8_string",
    "read_packet",
    "write_packet",
]
