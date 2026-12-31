"""Attachment type, limits and error contracts (FR-17, SECURITY §4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AttachmentKind = Literal["image", "pdf", "text", "office"]

# Stable error codes shared by the parser sandbox and the HTTP API.
ATTACHMENT_ERROR_MESSAGES: dict[str, str] = {
    "consent_required": "첨부 파일 분석과 전송에 대한 동의가 필요합니다.",
    "empty_file": "빈 파일은 첨부할 수 없습니다.",
    "too_large": "첨부 파일이 크기 제한을 초과했습니다.",
    "unsupported_type": "지원하지 않는 첨부 형식입니다.",
    "type_mismatch": "파일 확장자, MIME 형식과 실제 내용이 일치하지 않습니다.",
    "invalid_filename": "첨부 파일 이름을 확인해 주세요.",
    "active_content": "매크로, 스크립트, 실행 가능한 콘텐츠가 포함된 파일은 첨부할 수 없습니다.",
    "archive_unsafe": "압축 해제 경로나 심볼릭 링크가 안전하지 않습니다.",
    "archive_bomb": "압축 해제 크기가 허용 범위를 초과했습니다.",
    "encrypted_file": "암호화된 파일은 분석할 수 없습니다.",
    "parse_failed": "첨부 파일을 분석하지 못했습니다.",
    "parse_timeout": "첨부 파일 분석 시간이 제한을 초과했습니다.",
    "attachment_limit": "한 메시지에 첨부할 수 있는 파일 수를 초과했습니다.",
    "attachment_unavailable": "사용할 수 없거나 만료된 첨부 파일입니다.",
    "attachment_not_found": "첨부 파일을 찾을 수 없습니다.",
}


class AttachmentError(Exception):
    """A rejected or unparseable attachment with a stable error code."""

    def __init__(self, code: str, *, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
class AttachmentLimits:
    """Validated bounds for attachment ingestion (values are configuration)."""

    max_bytes: int = 10 * 1024 * 1024
    max_per_message: int = 8
    max_extracted_chars: int = 20_000
    max_pdf_pages: int = 200
    max_zip_entries: int = 2_000
    max_zip_uncompressed_bytes: int = 64 * 1024 * 1024
    max_compression_ratio: int = 100
    max_xml_bytes: int = 8 * 1024 * 1024
    max_image_pixels: int = 40_000_000
    max_image_dimension: int = 16_384
    max_parser_memory_bytes: int = 256 * 1024 * 1024
    parse_timeout_seconds: float = 15.0
    upload_ttl_seconds: int = 3_600

    def __post_init__(self) -> None:
        positive = (
            "max_bytes",
            "max_per_message",
            "max_extracted_chars",
            "max_pdf_pages",
            "max_zip_entries",
            "max_zip_uncompressed_bytes",
            "max_compression_ratio",
            "max_xml_bytes",
            "max_image_pixels",
            "max_image_dimension",
            "max_parser_memory_bytes",
            "parse_timeout_seconds",
            "upload_ttl_seconds",
        )
        for name in positive:
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or value <= 0
            ):
                raise ValueError(f"{name} must be positive")


DEFAULT_LIMITS = AttachmentLimits()


class ParsedAttachment(BaseModel):
    """Result of validating and extracting one attachment in the sandbox."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str
    mime: str
    kind: AttachmentKind
    size: int = Field(ge=0)
    content_hash: str
    extracted_text: str | None = None
    image_width: int | None = None
    image_height: int | None = None
