"""Attachment validation, extraction and untrusted context building (FR-17)."""

from pda_attachments.context import (
    UNTRUSTED_ATTACHMENT_NOTICE,
    AttachmentContextItem,
    build_attachment_context,
)
from pda_attachments.formats import (
    ALLOWED_FORMATS,
    DOCX_MIME,
    PPTX_MIME,
    XLSX_MIME,
    AllowedFormat,
    allowed_format_views,
    file_extension,
    resolve_format,
)
from pda_attachments.model import (
    ATTACHMENT_ERROR_MESSAGES,
    DEFAULT_LIMITS,
    AttachmentError,
    AttachmentKind,
    AttachmentLimits,
    ParsedAttachment,
)
from pda_attachments.parse import parse_attachment
from pda_attachments.sandbox import parse_in_sandbox

__all__ = [
    "ALLOWED_FORMATS",
    "ATTACHMENT_ERROR_MESSAGES",
    "DEFAULT_LIMITS",
    "DOCX_MIME",
    "PPTX_MIME",
    "UNTRUSTED_ATTACHMENT_NOTICE",
    "XLSX_MIME",
    "AllowedFormat",
    "AttachmentContextItem",
    "AttachmentError",
    "AttachmentKind",
    "AttachmentLimits",
    "ParsedAttachment",
    "allowed_format_views",
    "build_attachment_context",
    "file_extension",
    "parse_attachment",
    "parse_in_sandbox",
    "resolve_format",
]
