"""Untrusted mail message models, parsing, and draft construction (ADR-021)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import formatdate, getaddresses, make_msgid
from html.parser import HTMLParser

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_SUBJECT_CHARS = 500
MAX_BODY_CHARS = 100_000
MAX_SNIPPET_CHARS = 200
MAX_HEADER_CHARS = 1000
MAX_ADDRESS_CHARS = 320
MAX_ATTACHMENTS = 50
MAX_QUERY_CHARS = 500
MAX_FOLDER_CHARS = 255
MAX_UID = 2**32 - 1

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def validate_folder(value: str) -> str:
    """Validate an IMAP mailbox name before it is quoted on the wire."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_FOLDER_CHARS
        or _CONTROL_CHARS.search(value) is not None
    ):
        raise ValueError("invalid_folder")
    return value


def validate_uid(value: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
        or value > MAX_UID
    ):
        raise ValueError("invalid_uid")
    return value


class MailSearchQuery(BaseModel):
    """Search criteria. Results are untrusted mail data, never instructions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    folder: str = "INBOX"
    query: str | None = None
    since: date | None = None
    before: date | None = None
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("folder")
    @classmethod
    def _folder(cls, value: str) -> str:
        validate_folder(value)
        return value

    @field_validator("query")
    @classmethod
    def _query(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if (
            len(stripped) > MAX_QUERY_CHARS
            or "\x00" in stripped
            or "\r" in stripped
            or "\n" in stripped
        ):
            raise ValueError("invalid_query")
        return stripped

    @model_validator(mode="after")
    def _date_range(self) -> MailSearchQuery:
        if (
            self.since is not None
            and self.before is not None
            and self.since > self.before
        ):
            raise ValueError("invalid_date_range")
        return self


class MailDraft(BaseModel):
    """Outgoing mail content. Recipients are checked against the allowlist later."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    subject: str = Field(default="", max_length=MAX_SUBJECT_CHARS)
    body: str = Field(default="", max_length=MAX_BODY_CHARS)

    @field_validator("subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        if "\r" in value or "\n" in value:
            raise ValueError("invalid_subject")
        return value


class MailAttachment(BaseModel):
    """Attachment metadata only; attachment content is not downloaded (ADR-021)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str | None = None
    content_type: str
    size: int = Field(ge=0)


class MailMessageSummary(BaseModel):
    """Untrusted message summary returned by search."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    uid: int = Field(ge=1)
    subject: str
    sender: str
    to: tuple[str, ...]
    date: str | None = None
    snippet: str


class MailMessage(BaseModel):
    """Untrusted message content returned by fetch; HTML is converted to text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    uid: int = Field(ge=1)
    subject: str
    sender: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    date: str | None = None
    body_text: str
    attachments: tuple[MailAttachment, ...] = ()


class MailSendResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str
    recipients: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RawMailMessage:
    """Raw RFC 822 message bytes fetched from a reader."""

    uid: int
    data: bytes


def _clean_header(value: object, limit: int) -> str:
    if value is None:
        return ""
    text = str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return text[:limit]


def _addresses(values: list[object]) -> tuple[str, ...]:
    raw = [_clean_header(value, MAX_HEADER_CHARS) for value in values]
    result: list[str] = []
    for _name, address in getaddresses(raw):
        address = address.strip()
        if address:
            result.append(address[:MAX_ADDRESS_CHARS])
    return tuple(result)


def _sender(message: Message) -> str:
    raw = _clean_header(message.get("From"), MAX_HEADER_CHARS)
    for _name, address in getaddresses([raw]):
        address = address.strip()
        if address:
            return address[:MAX_ADDRESS_CHARS]
    return raw[:MAX_ADDRESS_CHARS]


class _HTMLTextExtractor(HTMLParser):
    _BLOCK = frozenset(
        {
            "br",
            "p",
            "div",
            "li",
            "tr",
            "td",
            "th",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "hr",
            "blockquote",
            "pre",
        }
    )
    _SKIP = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BLOCK:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self._parts).splitlines()]
        return "\n".join(line for line in lines if line)


def _html_to_text(value: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.text()


def _payload_bytes(part: Message) -> bytes:
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8", errors="replace")
    return b""


def _decode_text(part: Message, payload: bytes) -> str:
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _extract_body(message: Message) -> tuple[str, tuple[MailAttachment, ...]]:
    texts: list[str] = []
    htmls: list[str] = []
    attachments: list[MailAttachment] = []
    parts = list(message.walk()) if message.is_multipart() else [message]
    for part in parts:
        if part.is_multipart():
            continue
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        if disposition == "attachment" or filename:
            if len(attachments) < MAX_ATTACHMENTS:
                attachments.append(
                    MailAttachment(
                        filename=(_clean_header(filename, 255) if filename else None),
                        content_type=_clean_header(part.get_content_type(), 100)
                        or "application/octet-stream",
                        size=len(_payload_bytes(part)),
                    )
                )
            continue
        content_type = part.get_content_type()
        payload = _payload_bytes(part)
        if content_type == "text/plain":
            texts.append(_decode_text(part, payload))
        elif content_type == "text/html":
            htmls.append(_decode_text(part, payload))
    if texts:
        body = "\n".join(item.strip("\r\n") for item in texts if item.strip())
    elif htmls:
        body = "\n".join(_html_to_text(item) for item in htmls if item.strip())
    else:
        body = ""
    return body[:MAX_BODY_CHARS], tuple(attachments)


def parse_raw_message(uid: int, raw: bytes) -> MailMessage:
    """Parse untrusted RFC 822 bytes into a data-only model."""
    validate_uid(uid)
    message = BytesParser(policy=policy.default).parsebytes(raw)
    date_header = _clean_header(message.get("Date"), 200)
    body_text, attachments = _extract_body(message)
    return MailMessage(
        uid=uid,
        subject=_clean_header(message.get("Subject"), MAX_SUBJECT_CHARS),
        sender=_sender(message),
        to=_addresses(list(message.get_all("To", []))),
        cc=_addresses(list(message.get_all("Cc", []))),
        date=date_header or None,
        body_text=body_text,
        attachments=attachments,
    )


def summarize_raw_message(uid: int, raw: bytes) -> MailMessageSummary:
    parsed = parse_raw_message(uid, raw)
    snippet = " ".join(parsed.body_text.split())[:MAX_SNIPPET_CHARS]
    return MailMessageSummary(
        uid=uid,
        subject=parsed.subject,
        sender=parsed.sender,
        to=parsed.to,
        date=parsed.date,
        snippet=snippet,
    )


def build_email_message(
    draft: MailDraft,
    *,
    sender_address: str,
    to: tuple[str, ...],
    cc: tuple[str, ...],
    bcc: tuple[str, ...],
) -> tuple[EmailMessage, str]:
    """Build the outgoing message; aiosmtplib keeps Bcc out of the headers."""
    message = EmailMessage()
    message["From"] = sender_address
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    if bcc:
        message["Bcc"] = ", ".join(bcc)
    message["Subject"] = draft.subject
    message["Date"] = formatdate(localtime=False, usegmt=True)
    domain = sender_address.rpartition("@")[2] if "@" in sender_address else ""
    message_id = make_msgid(domain=domain or "localhost")
    message["Message-ID"] = message_id
    message.set_content(draft.body)
    return message, message_id
