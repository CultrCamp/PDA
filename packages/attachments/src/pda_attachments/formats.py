"""Allowed attachment formats and extension checks (FR-17, SECURITY §4)."""

from __future__ import annotations

from dataclasses import dataclass

from pda_attachments.model import AttachmentError, AttachmentKind

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


@dataclass(frozen=True, slots=True)
class AllowedFormat:
    kind: AttachmentKind
    mime: str
    extensions: tuple[str, ...]
    declared_mimes: tuple[str, ...]


# Extension, declared MIME and detected magic are all compared against this table.
ALLOWED_FORMATS: tuple[AllowedFormat, ...] = (
    AllowedFormat("image", "image/png", (".png",), ("image/png",)),
    AllowedFormat("image", "image/jpeg", (".jpg", ".jpeg"), ("image/jpeg",)),
    AllowedFormat("image", "image/webp", (".webp",), ("image/webp",)),
    AllowedFormat("pdf", "application/pdf", (".pdf",), ("application/pdf",)),
    AllowedFormat("text", "text/plain", (".txt", ".log"), ("text/plain",)),
    AllowedFormat(
        "text",
        "text/markdown",
        (".md",),
        ("text/markdown", "text/plain", "text/x-markdown"),
    ),
    AllowedFormat("text", "text/csv", (".csv",), ("text/csv", "text/plain")),
    AllowedFormat(
        "text", "application/json", (".json",), ("application/json", "text/plain")
    ),
    AllowedFormat("office", DOCX_MIME, (".docx",), (DOCX_MIME,)),
    AllowedFormat("office", XLSX_MIME, (".xlsx",), (XLSX_MIME,)),
    AllowedFormat("office", PPTX_MIME, (".pptx",), (PPTX_MIME,)),
)

# Macro-enabled, legacy OLE, web active content and executable/archive formats are
# refused before any parser runs.
ACTIVE_CONTENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".docm",
        ".dotm",
        ".xlsm",
        ".xltm",
        ".xlam",
        ".pptm",
        ".potm",
        ".ppam",
        ".ppsm",
        ".sldm",
        ".doc",
        ".dot",
        ".xls",
        ".xlt",
        ".ppt",
        ".pot",
        ".html",
        ".htm",
        ".xhtml",
        ".mht",
        ".mhtml",
        ".svg",
        ".svgz",
        ".xml",
        ".xsl",
        ".xslt",
        ".js",
        ".mjs",
        ".cjs",
        ".vbs",
        ".vbe",
        ".wsf",
        ".wsh",
        ".hta",
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".com",
        ".exe",
        ".dll",
        ".scr",
        ".msi",
        ".lnk",
        ".jar",
        ".class",
        ".swf",
        ".zip",
        ".rar",
        ".7z",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
    }
)

_BY_EXTENSION: dict[str, AllowedFormat] = {
    extension: fmt for fmt in ALLOWED_FORMATS for extension in fmt.extensions
}


def file_extension(filename: str) -> str:
    """Return the lower-case extension including the leading dot."""
    index = filename.rfind(".")
    if index <= 0 or index == len(filename) - 1:
        return ""
    return filename[index:].lower()


def resolve_format(filename: str) -> AllowedFormat:
    extension = file_extension(filename)
    if extension in ACTIVE_CONTENT_EXTENSIONS:
        raise AttachmentError("active_content")
    fmt = _BY_EXTENSION.get(extension)
    if fmt is None:
        raise AttachmentError("unsupported_type", status=415)
    return fmt


def allowed_format_views() -> list[dict[str, object]]:
    """Public description of accepted attachment formats for the UI."""
    return [
        {
            "kind": fmt.kind,
            "mime": fmt.mime,
            "extensions": list(fmt.extensions),
        }
        for fmt in ALLOWED_FORMATS
    ]
