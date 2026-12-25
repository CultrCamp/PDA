"""Seam: async SMTP/IMAP transports against protocol fakes and local test servers (ADR-021)."""

from __future__ import annotations

import asyncio
import re
import traceback
from datetime import date
from email.message import EmailMessage

import pytest

from pda_mail import (
    AioimaplibMailReader,
    AiosmtplibMailSender,
    ImapEndpoint,
    MailClientError,
    MailDraft,
    MailSearchQuery,
    SmtpEndpoint,
)
from pda_mail.messages import build_email_message
from pda_mail.model import MailCredentials


def _raw_message(subject: str = "Hello", body: str = "Hello body text") -> bytes:
    message = EmailMessage()
    message["From"] = "Sender <sender@example.test>"
    message["To"] = "ops@example.test"
    message["Subject"] = subject
    message["Date"] = "Thu, 25 Dec 2026 10:00:00 +0000"
    message.set_content(body)
    return message.as_bytes()


# NOTE: FakeImapServer and FakeSmtpServer intentionally keep separate server
# lifecycle boilerplate. They emulate different wire protocols (IMAP4rev1 vs
# SMTP), so keeping each test double self-contained preserves readable command
# assertions without introducing a shared abstraction for test-only code.
class FakeImapServer:
    def __init__(
        self,
        *,
        messages: dict[int, bytes] | None = None,
        search_uids: list[int] | None = None,
        login_ok: bool = True,
        select_ok: bool = True,
        delay_greeting: float = 0.0,
    ) -> None:
        self.messages = messages or {}
        self.search_uids = (
            search_uids if search_uids is not None else sorted(self.messages)
        )
        self.login_ok = login_ok
        self.select_ok = select_ok
        self.delay_greeting = delay_greeting
        self.commands: list[str] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._handlers: set[asyncio.Task[None]] = set()

    async def start(self) -> FakeImapServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()
        for task in list(self._handlers):
            task.cancel()
        if self._handlers:
            await asyncio.gather(*self._handlers, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        self._writers.add(writer)
        try:
            if self.delay_greeting:
                await asyncio.sleep(self.delay_greeting)
            writer.write(b"* OK fake ready\r\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                self.commands.append(text)
                tag, _, command = text.partition(" ")
                upper = command.upper()
                if upper.startswith("CAPABILITY"):
                    writer.write(b"* CAPABILITY IMAP4rev1\r\n")
                    writer.write(f"{tag} OK CAPABILITY completed\r\n".encode())
                elif upper.startswith("LOGIN"):
                    result = "OK" if self.login_ok else "NO"
                    writer.write(f"{tag} {result} LOGIN completed\r\n".encode())
                elif upper.startswith(("SELECT", "EXAMINE")):
                    if self.select_ok:
                        writer.write(b"* 1 EXISTS\r\n")
                        writer.write(f"{tag} OK SELECT completed\r\n".encode())
                    else:
                        writer.write(f"{tag} NO SELECT failed\r\n".encode())
                elif upper.startswith("UID SEARCH"):
                    uids = " ".join(str(uid) for uid in self.search_uids)
                    writer.write(f"* SEARCH {uids}\r\n".encode())
                    writer.write(f"{tag} OK SEARCH completed\r\n".encode())
                elif upper.startswith("UID FETCH"):
                    match = re.search(r"UID FETCH (\d+)", command, re.IGNORECASE)
                    uid = int(match.group(1)) if match else 0
                    data = self.messages.get(uid, b"")
                    writer.write(
                        f"* {uid} FETCH (UID {uid} BODY[] {{{len(data)}}}\r\n".encode()
                    )
                    writer.write(data)
                    writer.write(b")\r\n")
                    writer.write(f"{tag} OK FETCH completed\r\n".encode())
                elif upper.startswith("UID STORE"):
                    match = re.search(r"UID STORE (\d+)", command, re.IGNORECASE)
                    uid = int(match.group(1)) if match else 0
                    writer.write(
                        f"* {uid} FETCH (UID {uid} FLAGS (\\Seen))\r\n".encode()
                    )
                    writer.write(f"{tag} OK STORE completed\r\n".encode())
                elif upper.startswith("LOGOUT"):
                    writer.write(f"* BYE\r\n{tag} OK LOGOUT completed\r\n".encode())
                    await writer.drain()
                    break
                else:
                    writer.write(f"{tag} BAD unknown\r\n".encode())
                await writer.drain()
        except ConnectionError, asyncio.CancelledError:
            pass
        finally:
            self._writers.discard(writer)
            self._handlers.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001, S110 - best-effort test cleanup
                pass


class FakeSmtpServer:
    def __init__(
        self,
        *,
        auth_ok: bool = True,
        refuse_recipients: tuple[str, ...] = (),
    ) -> None:
        self.auth_ok = auth_ok
        self.refuse_recipients = refuse_recipients
        self.mail_from: list[str] = []
        self.rcpt_to: list[str] = []
        self.data_messages: list[bytes] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._handlers: set[asyncio.Task[None]] = set()

    async def start(self) -> FakeSmtpServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()
        for task in list(self._handlers):
            task.cancel()
        if self._handlers:
            await asyncio.gather(*self._handlers, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        self._writers.add(writer)
        try:
            writer.write(b"220 fake ESMTP\r\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                upper = text.upper()
                if upper.startswith(("EHLO", "HELO")):
                    writer.write(b"250-fake\r\n250 AUTH PLAIN\r\n")
                elif upper.startswith("AUTH PLAIN"):
                    if self.auth_ok:
                        writer.write(b"235 2.7.0 Authentication successful\r\n")
                    else:
                        writer.write(b"535 5.7.8 Authentication failed\r\n")
                elif upper.startswith("MAIL FROM:"):
                    self.mail_from.append(text.split(":", 1)[1].strip())
                    writer.write(b"250 OK\r\n")
                elif upper.startswith("RCPT TO:"):
                    recipient = text.split(":", 1)[1].strip()
                    self.rcpt_to.append(recipient)
                    if any(refused in recipient for refused in self.refuse_recipients):
                        writer.write(b"550 5.1.1 Recipient rejected\r\n")
                    else:
                        writer.write(b"250 OK\r\n")
                elif upper == "DATA":
                    writer.write(b"354 End data\r\n")
                    await writer.drain()
                    chunks: list[bytes] = []
                    while True:
                        data_line = await reader.readline()
                        if not data_line or data_line in (b".\r\n", b".\n"):
                            break
                        if data_line.startswith(b".."):
                            data_line = data_line[1:]
                        chunks.append(data_line)
                    self.data_messages.append(b"".join(chunks))
                    writer.write(b"250 OK queued\r\n")
                elif upper == "QUIT":
                    writer.write(b"221 Bye\r\n")
                    await writer.drain()
                    break
                else:
                    writer.write(b"250 OK\r\n")
                await writer.drain()
        except ConnectionError, asyncio.CancelledError:
            pass
        finally:
            self._writers.discard(writer)
            self._handlers.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001, S110 - best-effort test cleanup
                pass


def test_imap_reader_uses_body_peek_and_preserves_read_state() -> None:
    async def scenario() -> None:
        messages = {42: _raw_message("Hello"), 43: _raw_message("Second")}
        server = await FakeImapServer(messages=messages, search_uids=[42, 43]).start()
        try:
            reader = AioimaplibMailReader(timeout=2)
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            credentials = MailCredentials("reader@example.test", "imap-secret")
            query = MailSearchQuery(query="hello", since=date(2026, 12, 1), limit=1)
            found = await reader.search(endpoint, credentials, query)
            assert [item.uid for item in found] == [42]
            assert found[0].data == messages[42]
            assert any(
                'UID SEARCH CHARSET utf-8 TEXT "hello" SINCE 01-Dec-2026' in command
                for command in server.commands
            )
            assert any(
                "UID FETCH 42 (UID BODY.PEEK[])" in command
                for command in server.commands
            )
            assert not any(
                "UID STORE" in command or "+FLAGS" in command
                for command in server.commands
            )

            server.commands.clear()
            fetched = await reader.fetch(
                endpoint, credentials, "INBOX", 43, mark_read=False
            )
            assert fetched.uid == 43
            assert fetched.data == messages[43]
            assert any(
                "UID FETCH 43 (UID BODY.PEEK[])" in command
                for command in server.commands
            )
            assert not any("UID STORE" in command for command in server.commands)
        finally:
            await server.aclose()

    asyncio.run(scenario())


def test_imap_reader_sets_seen_only_on_explicit_mark_read() -> None:
    async def scenario() -> None:
        messages = {42: _raw_message(), 43: _raw_message("Second")}
        server = await FakeImapServer(messages=messages).start()
        try:
            reader = AioimaplibMailReader(timeout=2)
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            credentials = MailCredentials("reader@example.test", "imap-secret")

            await reader.fetch(endpoint, credentials, "INBOX", 42, mark_read=True)
            fetch_index = next(
                index
                for index, command in enumerate(server.commands)
                if "UID FETCH 42 (UID BODY.PEEK[])" in command
            )
            store_index = next(
                index
                for index, command in enumerate(server.commands)
                if "UID STORE 42 +FLAGS (\\Seen)" in command
            )
            assert fetch_index < store_index

            server.commands.clear()
            await reader.mark_read(endpoint, credentials, "INBOX", 42)
            assert any(
                "UID STORE 42 +FLAGS (\\Seen)" in command for command in server.commands
            )
            assert not any("UID FETCH" in command for command in server.commands)

            server.commands.clear()
            await reader.search(
                endpoint, credentials, MailSearchQuery(limit=2), mark_read=True
            )
            for uid in (42, 43):
                assert any(
                    f"UID FETCH {uid} (UID BODY.PEEK[])" in command
                    for command in server.commands
                )
                assert any(
                    f"UID STORE {uid} +FLAGS (\\Seen)" in command
                    for command in server.commands
                )
        finally:
            await server.aclose()

    asyncio.run(scenario())


def test_imap_reader_dedups_search_uids_and_honors_limit() -> None:
    async def scenario() -> None:
        messages = {42: _raw_message(), 43: _raw_message("Second")}
        server = await FakeImapServer(
            messages=messages, search_uids=[42, 42, 43]
        ).start()
        try:
            reader = AioimaplibMailReader(timeout=2)
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            credentials = MailCredentials("reader@example.test", "imap-secret")
            first = await reader.search(endpoint, credentials, MailSearchQuery(limit=1))
            assert [item.uid for item in first] == [42]
            second = await reader.search(
                endpoint, credentials, MailSearchQuery(limit=5)
            )
            assert [item.uid for item in second] == [42, 43]
        finally:
            await server.aclose()

    asyncio.run(scenario())


def test_imap_reader_maps_errors_to_safe_codes_without_credentials(caplog) -> None:
    async def scenario() -> None:
        endpoint = ImapEndpoint(host="127.0.0.1", port=0, tls=False)
        credentials = MailCredentials("reader@example.test", "imap-secret")

        server = await FakeImapServer(login_ok=False).start()
        try:
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            reader = AioimaplibMailReader(timeout=1)
            with caplog.at_level("WARNING"), pytest.raises(MailClientError) as denied:
                await reader.fetch(endpoint, credentials, "INBOX", 42)
            assert denied.value.code == "mail_imap_auth_failed"
            rendered = "".join(traceback.format_exception(denied.value))
            for leaked in (
                "reader@example.test",
                "imap-secret",
            ):
                assert leaked not in str(denied.value)
                assert leaked not in rendered
                assert leaked not in caplog.text
        finally:
            await server.aclose()

        server = await FakeImapServer(select_ok=False).start()
        try:
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            reader = AioimaplibMailReader(timeout=1)
            with pytest.raises(MailClientError) as failed_select:
                await reader.fetch(endpoint, credentials, "INBOX", 42)
            assert failed_select.value.code == "mail_imap_command_failed"
        finally:
            await server.aclose()

        server = await FakeImapServer(delay_greeting=0.5).start()
        try:
            endpoint = ImapEndpoint(host="127.0.0.1", port=server.port, tls=False)
            reader = AioimaplibMailReader(timeout=0.1)
            with pytest.raises(MailClientError) as timed_out:
                await reader.fetch(endpoint, credentials, "INBOX", 42)
            assert timed_out.value.code == "mail_imap_timeout"
        finally:
            await server.aclose()

        with pytest.raises(MailClientError) as invalid:
            await AioimaplibMailReader(timeout=1).fetch(
                endpoint, credentials, "INBOX\r\nLOGOUT", 42
            )
        assert invalid.value.code == "mail_message_invalid"
        with pytest.raises(MailClientError) as invalid_uid:
            await AioimaplibMailReader(timeout=1).fetch(
                endpoint, credentials, "INBOX", 0
            )
        assert invalid_uid.value.code == "mail_message_invalid"
        with pytest.raises(MailClientError) as missing:
            await AioimaplibMailReader(timeout=1).search(
                endpoint,
                MailCredentials(None, None),
                MailSearchQuery(),
            )
        assert missing.value.code == "mail_credentials_missing"

    asyncio.run(scenario())


def test_smtp_sender_transmits_all_recipients_and_strips_bcc_header() -> None:
    async def scenario() -> None:
        server = await FakeSmtpServer().start()
        try:
            sender = AiosmtplibMailSender(timeout=2)
            draft = MailDraft(
                to=("ops@example.test",),
                cc=("ops@example.test",),
                bcc=("ops@example.test",),
                subject="Hello",
                body="Body text",
            )
            message, message_id = build_email_message(
                draft,
                sender_address="sender@example.test",
                to=("ops@example.test",),
                cc=("ops@example.test",),
                bcc=("ops@example.test",),
            )
            await sender.send(
                SmtpEndpoint(host="127.0.0.1", port=server.port, tls=False),
                MailCredentials("sender@example.test", "smtp-secret"),
                message,
            )
            assert server.mail_from == ["<sender@example.test>"]
            assert server.rcpt_to == ["<ops@example.test>"] * 3
            assert len(server.data_messages) == 1
            data = server.data_messages[0]
            assert b"Bcc:" not in data
            assert b"To: ops@example.test" in data
            assert b"Cc: ops@example.test" in data
            assert b"Subject: Hello" in data
            assert b"Body text" in data
            assert message_id.encode() in data
        finally:
            await server.aclose()

    asyncio.run(scenario())


def test_smtp_sender_rejects_partial_recipient_refusal() -> None:
    async def scenario() -> None:
        server = await FakeSmtpServer(
            refuse_recipients=("blocked@example.test",)
        ).start()
        try:
            message = EmailMessage()
            message["From"] = "sender@example.test"
            message["To"] = "ops@example.test"
            message["Cc"] = "blocked@example.test"
            message["Subject"] = "Hi"
            message.set_content("Body")
            with pytest.raises(MailClientError) as denied:
                await AiosmtplibMailSender(timeout=2).send(
                    SmtpEndpoint(host="127.0.0.1", port=server.port, tls=False),
                    MailCredentials("sender@example.test", "smtp-secret"),
                    message,
                )
            assert denied.value.code == "mail_smtp_send_failed"
            assert "blocked@example.test" not in str(denied.value)
            assert "<ops@example.test>" in server.rcpt_to
            assert "<blocked@example.test>" in server.rcpt_to
        finally:
            await server.aclose()

    asyncio.run(scenario())


def test_smtp_sender_maps_auth_failure_and_connection_failure_safely(caplog) -> None:
    async def scenario() -> None:
        message = EmailMessage()
        message["From"] = "sender@example.test"
        message["To"] = "ops@example.test"
        message["Subject"] = "Hi"
        message.set_content("Body")
        credentials = MailCredentials("sender@example.test", "smtp-secret")

        server = await FakeSmtpServer(auth_ok=False).start()
        try:
            with caplog.at_level("WARNING"), pytest.raises(MailClientError) as denied:
                await AiosmtplibMailSender(timeout=1).send(
                    SmtpEndpoint(host="127.0.0.1", port=server.port, tls=False),
                    credentials,
                    message,
                )
            assert denied.value.code == "mail_smtp_auth_failed"
            rendered = "".join(traceback.format_exception(denied.value))
            for leaked in ("sender@example.test", "smtp-secret"):
                assert leaked not in str(denied.value)
                assert leaked not in rendered
                assert leaked not in caplog.text
        finally:
            await server.aclose()

        with pytest.raises(MailClientError) as missing:
            await AiosmtplibMailSender(timeout=1).send(
                SmtpEndpoint(host="127.0.0.1", port=1, tls=False),
                MailCredentials(None, None),
                message,
            )
        assert missing.value.code == "mail_credentials_missing"

    asyncio.run(scenario())


def test_smtp_sender_maps_connect_and_timeout_failures(monkeypatch) -> None:
    from aiosmtplib.errors import SMTPServerDisconnected

    message = EmailMessage()
    message["From"] = "sender@example.test"
    message["To"] = "ops@example.test"
    message["Subject"] = "Hi"
    message.set_content("Body")
    credentials = MailCredentials("sender@example.test", "smtp-secret")

    class DisconnectedSMTP:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self):
            raise SMTPServerDisconnected("connection failed")

        async def __aexit__(self, *exc: object) -> bool:
            return False

    monkeypatch.setattr("pda_mail.transport.aiosmtplib.SMTP", DisconnectedSMTP)

    async def disconnected() -> None:
        with pytest.raises(MailClientError) as unavailable:
            await AiosmtplibMailSender(timeout=1).send(
                SmtpEndpoint(host="smtp.example.test", tls=False),
                credentials,
                message,
            )
        assert unavailable.value.code == "mail_smtp_unavailable"

    asyncio.run(disconnected())

    class SlowSMTP:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def send_message(self, message: EmailMessage):
            await asyncio.sleep(1)
            return {}, "250 OK"

    monkeypatch.setattr("pda_mail.transport.aiosmtplib.SMTP", SlowSMTP)

    async def slow() -> None:
        with pytest.raises(MailClientError) as timed_out:
            await AiosmtplibMailSender(timeout=0.05).send(
                SmtpEndpoint(host="smtp.example.test", tls=False),
                credentials,
                message,
            )
        assert timed_out.value.code == "mail_smtp_timeout"

    asyncio.run(slow())


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (
            SmtpEndpoint(host="smtp.example.test", tls=True),
            {"port": 587, "start_tls": True, "use_tls": False},
        ),
        (
            SmtpEndpoint(host="smtp.example.test", port=465, tls=True),
            {"port": 465, "start_tls": False, "use_tls": True},
        ),
        (
            SmtpEndpoint(host="smtp.example.test", tls=False),
            {"port": 25, "start_tls": False, "use_tls": False},
        ),
    ],
)
def test_smtp_sender_maps_tls_options_and_timeout(
    monkeypatch, endpoint, expected
) -> None:
    captured: list[dict[str, object]] = []

    class StubSMTP:
        def __init__(self, **kwargs: object) -> None:
            captured.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def send_message(self, message: EmailMessage):
            return {}, "250 OK"

    monkeypatch.setattr("pda_mail.transport.aiosmtplib.SMTP", StubSMTP)

    async def scenario() -> None:
        message = EmailMessage()
        message["From"] = "sender@example.test"
        message["To"] = "ops@example.test"
        await AiosmtplibMailSender(timeout=3).send(
            endpoint,
            MailCredentials("sender@example.test", "smtp-secret"),
            message,
        )

    asyncio.run(scenario())
    assert len(captured) == 1
    kwargs = captured[0]
    for key, value in expected.items():
        assert kwargs[key] == value
    assert kwargs["hostname"] == "smtp.example.test"
    assert kwargs["timeout"] == 3
    assert kwargs["username"] == "sender@example.test"
    assert kwargs["password"] == "smtp-secret"
    if endpoint.tls:
        assert kwargs["tls_context"] is not None
    else:
        assert kwargs["tls_context"] is None
