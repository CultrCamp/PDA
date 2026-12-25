"""Async mail transports: aioimaplib reader and aiosmtplib sender (ADR-021)."""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from typing import Protocol, TypeVar

import aioimaplib
import aiosmtplib
from aiosmtplib.errors import (
    SMTPAuthenticationError,
    SMTPConnectError,
    SMTPConnectResponseError,
    SMTPConnectTimeoutError,
    SMTPServerDisconnected,
    SMTPTimeoutError,
)

from pda_mail.errors import MailClientError, MailClientErrorCode
from pda_mail.messages import (
    MailSearchQuery,
    RawMailMessage,
    validate_folder,
    validate_uid,
)
from pda_mail.model import MailCredentials

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 10.0

_IMAP_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class ImapEndpoint:
    host: str
    port: int | None = None
    tls: bool = True


@dataclass(frozen=True, slots=True)
class SmtpEndpoint:
    host: str
    port: int | None = None
    tls: bool = True


class MailReader(Protocol):
    """Async receive-side protocol; fakes replace IMAP in unit tests."""

    async def search(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        query: MailSearchQuery,
        *,
        mark_read: bool = False,
    ) -> list[RawMailMessage]: ...

    async def fetch(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        folder: str,
        uid: int,
        *,
        mark_read: bool = False,
    ) -> RawMailMessage: ...

    async def mark_read(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        folder: str,
        uid: int,
    ) -> None: ...


class MailSender(Protocol):
    """Async send-side protocol; fakes replace SMTP in unit tests."""

    async def send(
        self,
        endpoint: SmtpEndpoint,
        credentials: MailCredentials,
        message: EmailMessage,
    ) -> None: ...


def _imap_quote(value: str) -> str:
    if any(char in value for char in "\x00\r\n"):
        raise MailClientError("mail_message_invalid")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _imap_date(value: date) -> str:
    return f"{value.day:02d}-{_IMAP_MONTHS[value.month - 1]}-{value.year:04d}"


def _search_criteria(query: MailSearchQuery) -> tuple[str, ...]:
    criteria: list[str] = []
    if query.query is not None:
        criteria.extend(("TEXT", _imap_quote(query.query)))
    if query.since is not None:
        criteria.extend(("SINCE", _imap_date(query.since)))
    if query.before is not None:
        criteria.extend(("BEFORE", _imap_date(query.before)))
    if not criteria:
        criteria.append("ALL")
    return tuple(criteria)


def _parse_search_uids(response: aioimaplib.Response, *, limit: int) -> list[int]:
    uids: list[int] = []
    seen: set[int] = set()
    for line in response.lines:
        if not isinstance(line, (bytes, bytearray)):
            continue
        tokens = bytes(line).split()
        if tokens and tokens[0].upper() == b"SEARCH":
            tokens = tokens[1:]
        if not tokens or not all(token.isdigit() for token in tokens):
            continue
        for token in tokens:
            uid = int(token)
            if uid <= 0 or uid in seen:
                continue
            seen.add(uid)
            uids.append(uid)
            if len(uids) >= limit:
                return uids
    return uids


def _literal_data(response: aioimaplib.Response) -> bytes:
    for line in response.lines:
        if isinstance(line, (bytearray, memoryview)):
            return bytes(line)
    raise MailClientError("mail_imap_command_failed")


class AioimaplibMailReader:
    """Async IMAP reader built on aioimaplib; fetch always uses BODY.PEEK."""

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        if timeout <= 0:
            raise ValueError("timeout_must_be_positive")
        self.timeout = timeout

    def _client(self, endpoint: ImapEndpoint) -> aioimaplib.IMAP4:
        if not endpoint.host:
            raise MailClientError("mail_imap_unavailable")
        port = (
            endpoint.port
            if endpoint.port is not None
            else (993 if endpoint.tls else 143)
        )
        if endpoint.tls:
            return aioimaplib.IMAP4_SSL(endpoint.host, port, timeout=self.timeout)
        return aioimaplib.IMAP4(endpoint.host, port, timeout=self.timeout)

    async def _call(
        self, awaitable: Awaitable[T], *, failure: MailClientErrorCode
    ) -> T:
        try:
            return await asyncio.wait_for(awaitable, self.timeout)
        except MailClientError:
            raise
        except TimeoutError, aioimaplib.CommandTimeout:
            raise MailClientError("mail_imap_timeout") from None
        except Exception:  # noqa: BLE001 - never leak transport error text
            raise MailClientError(failure) from None

    @asynccontextmanager
    async def _session(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        folder: str,
    ) -> AsyncGenerator[aioimaplib.IMAP4]:
        if not credentials.username or not credentials.password:
            raise MailClientError("mail_credentials_missing")
        try:
            folder_arg = _imap_quote(validate_folder(folder))
        except ValueError:
            raise MailClientError("mail_message_invalid") from None
        client: aioimaplib.IMAP4 | None = None
        try:
            try:
                client = self._client(endpoint)
            except MailClientError:
                raise
            except Exception:  # noqa: BLE001 - never leak transport error text
                raise MailClientError("mail_imap_unavailable") from None
            await self._call(
                client.wait_hello_from_server(), failure="mail_imap_unavailable"
            )
            response = await self._call(
                client.login(credentials.username, credentials.password),
                failure="mail_imap_auth_failed",
            )
            if response.result != "OK":
                raise MailClientError("mail_imap_auth_failed")
            response = await self._call(
                client.select(folder_arg), failure="mail_imap_command_failed"
            )
            if response.result != "OK":
                raise MailClientError("mail_imap_command_failed")
            yield client
        except MailClientError as exc:
            logger.warning("mail_imap_failed code=%s", exc.code)
            raise
        finally:
            if client is not None:
                try:
                    await asyncio.wait_for(client.logout(), min(self.timeout, 2.0))
                except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                    pass
                transport = getattr(
                    getattr(client, "protocol", None), "transport", None
                )
                if transport is not None:
                    transport.close()
                task = getattr(client, "_client_task", None)
                if task is not None and not task.done():
                    task.cancel()

    async def _fetch_raw(self, client: aioimaplib.IMAP4, uid: int) -> bytes:
        response = await self._call(
            client.uid("fetch", str(uid), "(UID BODY.PEEK[])"),
            failure="mail_imap_command_failed",
        )
        if response.result != "OK":
            raise MailClientError("mail_imap_command_failed")
        return _literal_data(response)

    async def _store_seen(self, client: aioimaplib.IMAP4, uid: int) -> None:
        response = await self._call(
            client.uid("store", str(uid), "+FLAGS", r"(\Seen)"),
            failure="mail_imap_command_failed",
        )
        if response.result != "OK":
            raise MailClientError("mail_imap_command_failed")

    async def search(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        query: MailSearchQuery,
        *,
        mark_read: bool = False,
    ) -> list[RawMailMessage]:
        criteria = _search_criteria(query)
        messages: list[RawMailMessage] = []
        async with self._session(endpoint, credentials, query.folder) as client:
            response = await self._call(
                client.uid_search(*criteria),
                failure="mail_imap_command_failed",
            )
            if response.result != "OK":
                raise MailClientError("mail_imap_command_failed")
            for uid in _parse_search_uids(response, limit=query.limit):
                data = await self._fetch_raw(client, uid)
                messages.append(RawMailMessage(uid=uid, data=data))
                if mark_read:
                    await self._store_seen(client, uid)
        return messages

    async def fetch(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        folder: str,
        uid: int,
        *,
        mark_read: bool = False,
    ) -> RawMailMessage:
        try:
            validate_folder(folder)
            validate_uid(uid)
        except ValueError:
            raise MailClientError("mail_message_invalid") from None
        async with self._session(endpoint, credentials, folder) as client:
            data = await self._fetch_raw(client, uid)
            if mark_read:
                await self._store_seen(client, uid)
        return RawMailMessage(uid=uid, data=data)

    async def mark_read(
        self,
        endpoint: ImapEndpoint,
        credentials: MailCredentials,
        folder: str,
        uid: int,
    ) -> None:
        try:
            validate_folder(folder)
            validate_uid(uid)
        except ValueError:
            raise MailClientError("mail_message_invalid") from None
        async with self._session(endpoint, credentials, folder) as client:
            await self._store_seen(client, uid)


class AiosmtplibMailSender:
    """Async SMTP sender built on aiosmtplib."""

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        if timeout <= 0:
            raise ValueError("timeout_must_be_positive")
        self.timeout = timeout

    async def send(
        self,
        endpoint: SmtpEndpoint,
        credentials: MailCredentials,
        message: EmailMessage,
    ) -> None:
        if not endpoint.host:
            raise MailClientError("mail_smtp_unavailable")
        if not credentials.username or not credentials.password:
            raise MailClientError("mail_credentials_missing")
        if endpoint.tls:
            port = endpoint.port if endpoint.port is not None else 587
            use_tls = port == 465
            start_tls = not use_tls
        else:
            port = endpoint.port if endpoint.port is not None else 25
            use_tls = False
            start_tls = False
        tls_context = (
            ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
            if endpoint.tls
            else None
        )
        try:
            smtp = aiosmtplib.SMTP(
                hostname=endpoint.host,
                port=port,
                username=credentials.username,
                password=credentials.password,
                timeout=self.timeout,
                use_tls=use_tls,
                start_tls=start_tls,
                tls_context=tls_context,
            )
            async with smtp:
                errors, _response = await asyncio.wait_for(
                    smtp.send_message(message), self.timeout
                )
            if errors:
                logger.warning("mail_smtp_failed code=mail_smtp_send_failed")
                raise MailClientError("mail_smtp_send_failed")
        except MailClientError:
            raise
        except TimeoutError, SMTPTimeoutError, SMTPConnectTimeoutError:
            logger.warning("mail_smtp_failed code=mail_smtp_timeout")
            raise MailClientError("mail_smtp_timeout") from None
        except SMTPAuthenticationError:
            logger.warning("mail_smtp_failed code=mail_smtp_auth_failed")
            raise MailClientError("mail_smtp_auth_failed") from None
        except SMTPConnectError, SMTPConnectResponseError, SMTPServerDisconnected:
            logger.warning("mail_smtp_failed code=mail_smtp_unavailable")
            raise MailClientError("mail_smtp_unavailable") from None
        except Exception:  # noqa: BLE001 - never leak transport error text
            logger.warning("mail_smtp_failed code=mail_smtp_send_failed")
            raise MailClientError("mail_smtp_send_failed") from None
