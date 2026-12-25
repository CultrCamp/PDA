"""Attachment validation and extraction pipeline (runs inside the parser sandbox)."""

from __future__ import annotations

import hashlib
import unicodedata

from pda_attachments.archive import parse_office
from pda_attachments.formats import AllowedFormat, file_extension, resolve_format
from pda_attachments.image import image_dimensions, sniff_image
from pda_attachments.model import (
    DEFAULT_LIMITS,
    AttachmentError,
    AttachmentLimits,
    ParsedAttachment,
)
from pda_attachments.pdf import parse_pdf
from pda_attachments.text import clean_text

MAX_FILENAME_LENGTH = 255
_PDF_SIGNATURE = b"%PDF-"
_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def validate_filename(filename: str) -> str:
    if not filename or len(filename) > MAX_FILENAME_LENGTH:
        raise AttachmentError("invalid_filename")
    if filename != filename.strip() or filename in {".", ".."}:
        raise AttachmentError("invalid_filename")
    if filename.endswith("."):
        raise AttachmentError("invalid_filename")
    if any(ch in filename for ch in "/\\") or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in filename
    ):
        raise AttachmentError("invalid_filename")
    if not file_extension(filename):
        raise AttachmentError("invalid_filename")
    return unicodedata.normalize("NFC", filename)


def normalize_declared_mime(declared_mime: str) -> str:
    return declared_mime.split(";", 1)[0].strip().lower()


def _is_text_bytes(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return not any(
        ord(ch) < 32 and ch not in "\t\n\r\f" or ord(ch) == 127 for ch in text
    )


def sniff_mime(data: bytes) -> str | None:
    """Detect the actual content type from bytes, independent of client metadata."""
    image = sniff_image(data)
    if image is not None:
        return image
    if _PDF_SIGNATURE in data[:1024]:
        return "application/pdf"
    if data.startswith(_ZIP_SIGNATURES):
        return "application/zip"
    if _is_text_bytes(data):
        return "text/plain"
    return None


def _expected_magic(fmt: AllowedFormat) -> str:
    if fmt.kind == "office":
        return "application/zip"
    if fmt.kind == "text":
        return "text/plain"
    return fmt.mime


def parse_attachment(
    data: bytes,
    filename: str,
    declared_mime: str,
    limits: AttachmentLimits = DEFAULT_LIMITS,
) -> ParsedAttachment:
    if not data:
        raise AttachmentError("empty_file")
    if len(data) > limits.max_bytes:
        raise AttachmentError("too_large", status=413)
    safe_name = validate_filename(filename)
    fmt = resolve_format(safe_name)
    declared = normalize_declared_mime(declared_mime)
    if declared not in fmt.declared_mimes:
        raise AttachmentError("type_mismatch", status=415)
    if sniff_mime(data) != _expected_magic(fmt):
        raise AttachmentError("type_mismatch", status=415)

    width: int | None = None
    height: int | None = None
    extracted: str | None = None
    if fmt.kind == "image":
        width, height = image_dimensions(data, fmt.mime)
        if (
            width > limits.max_image_dimension
            or height > limits.max_image_dimension
            or width * height > limits.max_image_pixels
        ):
            raise AttachmentError("too_large", status=413)
    elif fmt.kind == "pdf":
        extracted = parse_pdf(data, limits)
    elif fmt.kind == "office":
        extracted = parse_office(data, fmt.mime, limits)
    else:
        extracted = clean_text(data.decode("utf-8-sig"), limits.max_extracted_chars)
    return ParsedAttachment(
        filename=safe_name,
        mime=fmt.mime,
        kind=fmt.kind,
        size=len(data),
        content_hash=hashlib.sha256(data).hexdigest(),
        extracted_text=extracted,
        image_width=width,
        image_height=height,
    )
