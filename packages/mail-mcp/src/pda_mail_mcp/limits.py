"""Deterministic size caps for mail MCP tool results (ADR-021)."""

from __future__ import annotations

import json

from pydantic import BaseModel

from pda_mail.messages import MailMessageSummary

from .models import (
    MailGetResult,
    MailMarkReadResult,
    MailSearchResult,
    MailSendResult,
)


def _encoded_size(model: BaseModel) -> int:
    return len(
        json.dumps(
            model.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )


def fit_get_result(result: MailGetResult, max_bytes: int) -> MailGetResult:
    """Trim a message body to fit the cap; never drops structural fields."""
    if _encoded_size(result) <= max_bytes:
        return result
    message = result.message
    base = result.model_copy(
        update={
            "message": message.model_copy(update={"body_text": ""}),
            "truncated": True,
        }
    )
    if _encoded_size(base) > max_bytes:
        return _shrink_get_skeleton(result, max_bytes)
    low, high = 0, len(message.body_text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = base.model_copy(
            update={
                "message": message.model_copy(
                    update={"body_text": message.body_text[:mid]}
                )
            }
        )
        if _encoded_size(candidate) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    return base.model_copy(
        update={
            "message": message.model_copy(update={"body_text": message.body_text[:low]})
        }
    )


def _shrink_get_skeleton(result: MailGetResult, max_bytes: int) -> MailGetResult:
    message = result.message
    attachments = list(message.attachments)
    to = list(message.to)
    cc = list(message.cc)
    subject = message.subject
    sender = message.sender
    date = message.date
    folder = result.folder
    current = result.model_copy(
        update={
            "message": message.model_copy(update={"body_text": ""}),
            "truncated": True,
        }
    )
    while _encoded_size(current) > max_bytes:
        if attachments:
            attachments.pop()
        elif cc:
            cc.pop()
        elif to:
            to.pop()
        elif subject:
            subject = subject[: len(subject) // 2]
        elif sender:
            sender = sender[: len(sender) // 2]
        elif date:
            date = None
        elif folder:
            folder = folder[: len(folder) // 2]
        else:
            break
        current = result.model_copy(
            update={
                "folder": folder,
                "message": message.model_copy(
                    update={
                        "body_text": "",
                        "attachments": tuple(attachments),
                        "to": tuple(to),
                        "cc": tuple(cc),
                        "subject": subject,
                        "sender": sender,
                        "date": date,
                    }
                ),
                "truncated": True,
            }
        )
    if _encoded_size(current) > max_bytes:
        raise ValueError("result_size_cap_unreachable")
    return current


def fit_search_result(result: MailSearchResult, max_bytes: int) -> MailSearchResult:
    """Keep the longest fitting prefix and report omitted message count."""
    if _encoded_size(result) <= max_bytes:
        return result
    messages = list(result.messages)
    total = len(messages)

    def build(kept: int) -> MailSearchResult:
        return result.model_copy(
            update={
                "messages": messages[:kept],
                "truncated": True,
                "omitted": total - kept,
            }
        )

    low, high = 0, total
    while low < high:
        mid = (low + high + 1) // 2
        if _encoded_size(build(mid)) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    if low > 0:
        return build(low)
    if not messages:
        return _shrink_search_folder(result, max_bytes)
    first = _shrink_summary(messages[0], result, total, max_bytes)
    if first is not None:
        return first
    empty = result.model_copy(
        update={"messages": [], "truncated": True, "omitted": total}
    )
    if _encoded_size(empty) <= max_bytes:
        return empty
    return _shrink_search_folder(empty, max_bytes)


def _shrink_summary(
    summary: MailMessageSummary,
    result: MailSearchResult,
    total: int,
    max_bytes: int,
) -> MailSearchResult | None:
    snippet = summary.snippet
    subject = summary.subject
    sender = summary.sender
    to = list(summary.to)
    date = summary.date
    folder = result.folder
    current = summary
    while True:
        candidate = result.model_copy(
            update={
                "folder": folder,
                "messages": [current],
                "truncated": True,
                "omitted": total - 1,
            }
        )
        if _encoded_size(candidate) <= max_bytes:
            return candidate
        if snippet:
            snippet = snippet[: len(snippet) // 2]
        elif subject:
            subject = subject[: len(subject) // 2]
        elif sender:
            sender = sender[: len(sender) // 2]
        elif to:
            to.pop()
        elif date:
            date = None
        elif folder:
            folder = folder[: len(folder) // 2]
        else:
            return None
        current = summary.model_copy(
            update={
                "snippet": snippet,
                "subject": subject,
                "sender": sender,
                "to": tuple(to),
                "date": date,
            }
        )


def _shrink_search_folder(result: MailSearchResult, max_bytes: int) -> MailSearchResult:
    folder = result.folder
    current = result
    while _encoded_size(current) > max_bytes and folder:
        folder = folder[: len(folder) // 2]
        current = result.model_copy(update={"folder": folder, "truncated": True})
    if _encoded_size(current) > max_bytes:
        raise ValueError("result_size_cap_unreachable")
    return current


def fit_mark_read_result(
    result: MailMarkReadResult, max_bytes: int
) -> MailMarkReadResult:
    """Shrink the folder only when the fixed result skeleton exceeds the cap."""
    if _encoded_size(result) <= max_bytes:
        return result
    folder = result.folder
    current = result
    while _encoded_size(current) > max_bytes and folder:
        folder = folder[: len(folder) // 2]
        current = result.model_copy(update={"folder": folder})
    if _encoded_size(current) > max_bytes:
        raise ValueError("result_size_cap_unreachable")
    return current


def fit_send_result(result: MailSendResult, max_bytes: int) -> MailSendResult:
    """Keep the longest fitting recipient prefix and report truncation."""
    if _encoded_size(result) <= max_bytes:
        return result
    recipients = list(result.recipients)
    total = len(recipients)

    def build(kept: int) -> MailSendResult:
        return result.model_copy(
            update={"recipients": tuple(recipients[:kept]), "truncated": True}
        )

    low, high = 0, total
    while low < high:
        mid = (low + high + 1) // 2
        if _encoded_size(build(mid)) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    if _encoded_size(build(low)) <= max_bytes:
        return build(low)
    message_id = result.message_id
    current = build(0)
    while _encoded_size(current) > max_bytes and message_id:
        message_id = message_id[: len(message_id) // 2]
        current = result.model_copy(
            update={"message_id": message_id, "recipients": (), "truncated": True}
        )
    if _encoded_size(current) > max_bytes:
        raise ValueError("result_size_cap_unreachable")
    return current
