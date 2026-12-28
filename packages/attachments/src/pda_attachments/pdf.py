"""PDF active-content inspection and text extraction via pypdf."""

from __future__ import annotations

from io import BytesIO

from pda_attachments.model import AttachmentError, AttachmentLimits
from pda_attachments.text import clean_text

# PDF names that execute code, launch applications or embed active payloads.
_BLOCKED_PDF_KEYS = frozenset(
    {
        "/JS",
        "/JavaScript",
        "/OpenAction",
        "/AA",
        "/Launch",
        "/EmbeddedFile",
        "/EmbeddedFiles",
        "/EF",
        "/FS",
        "/RichMedia",
        "/XFA",
        "/SubmitForm",
        "/ImportData",
    }
)
# Dictionaries declaring these /Type values carry embedded or rich media payloads.
_BLOCKED_PDF_TYPES = frozenset({"/EmbeddedFile", "/RichMedia", "/XFA"})
# Action /S values that execute code, launch applications or submit/import data.
_BLOCKED_PDF_ACTION_TYPES = frozenset(
    {
        "/Launch",
        "/SubmitForm",
        "/GoToR",
        "/GoToE",
        "/JavaScript",
        "/ImportData",
        "/RichMediaExecute",
    }
)
# Annotation /Subtype values that embed active media.
_BLOCKED_PDF_SUBTYPES = frozenset({"/RichMedia", "/Screen", "/Movie", "/Sound"})
_MAX_WALK_DEPTH = 64
_MAX_WALK_NODES = 5_000


def _resolve_pdf_value(value: object) -> object:
    from pypdf.generic import IndirectObject

    if isinstance(value, IndirectObject):
        try:
            return value.get_object()
        except Exception:  # noqa: BLE001 - broken references are rejected as parse_failed.
            raise AttachmentError("parse_failed") from None
    return value


def _walk_pdf(value: object, visited: set[int], depth: int, budget: list[int]) -> None:
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    if depth > _MAX_WALK_DEPTH or budget[0] <= 0:
        return
    budget[0] -= 1
    if isinstance(value, IndirectObject):
        idnum = value.idnum
        if idnum in visited:
            return
        visited.add(idnum)
        try:
            value = value.get_object()
        except Exception:  # noqa: BLE001 - broken references are rejected as parse_failed.
            raise AttachmentError("parse_failed") from None
    if isinstance(value, DictionaryObject):
        for key, item in value.items():
            key_name = str(key)
            if key_name in _BLOCKED_PDF_KEYS:
                raise AttachmentError("active_content")
            if key_name == "/Type" and str(item) in _BLOCKED_PDF_TYPES:
                raise AttachmentError("active_content")
            if key_name == "/S" and (
                str(_resolve_pdf_value(item)) in _BLOCKED_PDF_ACTION_TYPES
            ):
                raise AttachmentError("active_content")
            if key_name == "/Subtype" and (
                str(_resolve_pdf_value(item)) in _BLOCKED_PDF_SUBTYPES
            ):
                raise AttachmentError("active_content")
            _walk_pdf(item, visited, depth + 1, budget)
    elif isinstance(value, ArrayObject):
        for item in value:
            _walk_pdf(item, visited, depth + 1, budget)


def parse_pdf(data: bytes, limits: AttachmentLimits) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise AttachmentError("encrypted_file")
        _walk_pdf(reader.root_object, set(), 0, [_MAX_WALK_NODES])
        pages = list(reader.pages)
    except AttachmentError:
        raise
    except Exception:  # noqa: BLE001 - untrusted input; any parser failure rejects the file.
        raise AttachmentError("parse_failed") from None
    if len(pages) > limits.max_pdf_pages:
        raise AttachmentError("too_large", status=413)
    chunks: list[str] = []
    collected = 0
    for page in pages:
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - untrusted input; extraction failure rejects the file.
            raise AttachmentError("parse_failed") from None
        chunks.append(text)
        collected += len(text)
        if collected > limits.max_extracted_chars:
            break
    return clean_text("\n".join(chunks), limits.max_extracted_chars)
