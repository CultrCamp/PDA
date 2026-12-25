"""Image magic checks and dimension parsing without an image codec."""

from __future__ import annotations

import struct

from pda_attachments.model import AttachmentError

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


def sniff_image(data: bytes) -> str | None:
    if data.startswith(_PNG_SIGNATURE):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_dimensions(data: bytes, mime: str) -> tuple[int, int]:
    try:
        if mime == "image/png":
            width, height = _png_dimensions(data)
        elif mime == "image/jpeg":
            width, height = _jpeg_dimensions(data)
        elif mime == "image/webp":
            width, height = _webp_dimensions(data)
        else:
            raise AttachmentError("unsupported_type", status=415)
    except AttachmentError:
        raise
    except IndexError, struct.error, ValueError:
        raise AttachmentError("parse_failed") from None
    if width <= 0 or height <= 0:
        raise AttachmentError("parse_failed")
    return width, height


def _png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise AttachmentError("parse_failed")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    index = 2
    length = len(data)
    while index + 1 < length:
        if data[index] != 0xFF:
            raise AttachmentError("parse_failed")
        marker = data[index + 1]
        if marker == 0xFF:
            index += 1
            continue
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > length:
            raise AttachmentError("parse_failed")
        segment_length = int.from_bytes(data[index + 2 : index + 4], "big")
        if segment_length < 2 or index + 2 + segment_length > length:
            raise AttachmentError("parse_failed")
        if marker in _JPEG_SOF_MARKERS:
            if segment_length < 7:
                raise AttachmentError("parse_failed")
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        index += 2 + segment_length
    raise AttachmentError("parse_failed")


def _webp_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 20:
        raise AttachmentError("parse_failed")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        if len(data) < 30 or data[23:26] != b"\x9d\x01\x2a":
            raise AttachmentError("parse_failed")
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return width, height
    if chunk == b"VP8L":
        if len(data) < 25 or data[20] != 0x2F:
            raise AttachmentError("parse_failed")
        bits = struct.unpack("<I", data[21:25])[0]
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return width, height
    if chunk == b"VP8X":
        if len(data) < 30:
            raise AttachmentError("parse_failed")
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise AttachmentError("parse_failed")
