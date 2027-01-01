"""Attachment API routes, consent, scope, download isolation and ephemeral tests (FR-17, #33)."""

import asyncio
import struct
import zlib
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_attachments import AttachmentLimits
from pda_persistence.chat import (
    ActiveSnapshot,
    AttachmentGone,
    AttachmentStorageUnavailable,
    ChatMissing,
)
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.routing import RoutingChat

ORIGIN = "http://testserver"


def png_bytes(width: int = 2, height: int = 2) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return signature + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


class _EmptyDurableAttachments:
    """Durable attachment store double that records calls and reports missing rows."""

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def __getattr__(self, name: str):
        async def fail(*args, **kwargs):
            del args, kwargs
            self._calls.append(name)
            raise ChatMissing

        return fail


class _EphemeralRouting(RoutingChat):
    """RoutingChat whose durable side is empty: only temporary data exists."""

    def __init__(self, ephemeral: EphemeralConversationStore) -> None:
        super().__init__(cast(Any, None), cast(Any, None), ephemeral)
        self.durable_calls: list[str] = []
        self._attachments = cast(Any, _EmptyDurableAttachments(self.durable_calls))

    def _durable(self, name: str):
        self.durable_calls.append(name)
        raise ChatMissing

    async def active(self, owner_id: UUID):
        if await self.ephemeral.has_active(owner_id):
            return await super().active(owner_id)
        return self._durable("active")

    async def active_pending_jobs(self, owner_id: UUID) -> int:
        del owner_id
        return 0

    async def active_snapshot(self, owner_id: UUID) -> ActiveSnapshot:
        del owner_id
        return ActiveSnapshot(persona_id=uuid4(), persona_name="Main")

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ):
        if await self.ephemeral.has_active(owner_id):
            return await super().submit(
                owner_id, key, text, trace_id, attachment_ids=attachment_ids
            )
        return self._durable("submit")

    async def messages(self, owner_id, after, limit, **kwargs):
        if await self.ephemeral.has_active(owner_id):
            return await super().messages(owner_id, after, limit, **kwargs)
        return self._durable("messages")

    async def events(self, owner_id, after, limit):
        if await self.ephemeral.has_active(owner_id):
            return await super().events(owner_id, after, limit)
        return self._durable("events")


def _store() -> tuple[_EphemeralRouting, UUID]:
    owner_id = uuid4()
    ephemeral = EphemeralConversationStore()
    asyncio.run(
        ephemeral.start(
            owner_id,
            ActiveSnapshot(persona_id=uuid4(), persona_name="Main"),
        )
    )
    return _EphemeralRouting(ephemeral), owner_id


def _client(chat: Any, owner_id: UUID) -> TestClient:
    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = chat
    return TestClient(app, base_url=ORIGIN)


def pdf_with_action(action: str) -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R "
            b"/Annots [<< /Type /Annot /Subtype /Link /Rect [0 0 100 100] "
            + action.encode()
            + b" >>] /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length 44 >>\nstream\nBT /F1 12 Tf 10 100 Td (hello pdf) Tj ET\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def _upload(
    client: TestClient,
    *,
    filename: str = "notes.txt",
    data: bytes = b"hello attachment",
    mime: str = "text/plain",
    consent: bool | None = True,
    persist: bool | None = None,
):
    form: dict[str, str] = {}
    if consent is not None:
        form["consent"] = "true" if consent else "false"
    if persist is not None:
        form["persist"] = "true" if persist else "false"
    return client.post(
        "/api/v1/attachments",
        headers={"Origin": ORIGIN},
        data=form,
        files={"file": (filename, data, mime)},
    )


def test_upload_requires_consent_and_rejects_invalid_inputs(monkeypatch) -> None:
    store, owner_id = _store()
    client = _client(store, owner_id)
    with client:
        missing = _upload(client, consent=None)
        assert missing.status_code == 422
        assert missing.json()["code"] == "consent_required"
        denied = _upload(client, consent=False)
        assert denied.status_code == 422
        assert denied.json()["code"] == "consent_required"

        accepted = _upload(client, filename="notes.txt", data=b"hello")
        assert accepted.status_code == 201, accepted.text
        body = accepted.json()
        assert body["filename"] == "notes.txt"
        assert body["kind"] == "text"
        assert body["mime"] == "text/plain"
        assert body["size"] == 5
        assert body["status"] == "uploaded"
        assert body["consent"] is True
        assert body["has_derived"] is True
        assert body["expires_at"] is not None
        assert len(body["content_hash"]) == 64

        macro = _upload(
            client, filename="macro.docm", data=b"MZ", mime="application/octet-stream"
        )
        assert macro.status_code == 422
        assert macro.json()["code"] == "active_content"
        active_pdf = _upload(
            client,
            filename="active.pdf",
            data=pdf_with_action("/A << /S /Launch /F (calc.exe) >>"),
            mime="application/pdf",
        )
        assert active_pdf.status_code == 422
        assert active_pdf.json()["code"] == "active_content"
        unknown = _upload(client, filename="data.xyz", data=b"x", mime="text/plain")
        assert unknown.status_code == 415
        assert unknown.json()["code"] == "unsupported_type"
        mismatch = _upload(client, filename="fake.png", data=b"plain", mime="image/png")
        assert mismatch.status_code == 415
        assert mismatch.json()["code"] == "type_mismatch"

        monkeypatch.setattr(
            "pda_api.attachments.DEFAULT_LIMITS", AttachmentLimits(max_bytes=8)
        )
        too_large = _upload(client, data=b"0123456789")
        assert too_large.status_code == 413
        assert too_large.json()["code"] == "too_large"

        limits = client.get("/api/v1/attachments/limits")
        assert limits.status_code == 200
        assert limits.json()["max_per_message"] == 8
        assert {item["kind"] for item in limits.json()["allowed"]} == {
            "image",
            "pdf",
            "text",
            "office",
        }


def test_upload_requires_same_origin() -> None:
    store, owner_id = _store()
    client = _client(store, owner_id)
    with client:
        response = client.post(
            "/api/v1/attachments",
            data={"consent": "true"},
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        assert response.status_code == 403


def test_download_headers_delete_state_and_cross_owner_scope() -> None:
    store, owner_id = _store()
    client = _client(store, owner_id)
    image = png_bytes()
    with client:
        uploaded = _upload(client, filename="photo.png", data=image, mime="image/png")
        assert uploaded.status_code == 201, uploaded.text
        attachment_id = uploaded.json()["id"]
        assert uploaded.json()["kind"] == "image"

        detail = client.get(f"/api/v1/attachments/{attachment_id}")
        assert detail.status_code == 200
        assert detail.json()["id"] == attachment_id

        download = client.get(f"/api/v1/attachments/{attachment_id}/content")
        assert download.status_code == 200
        assert download.content == image
        assert download.headers["content-type"].startswith("image/png")
        assert download.headers["content-disposition"].startswith("attachment;")
        assert "photo.png" in download.headers["content-disposition"]
        assert download.headers["x-content-type-options"] == "nosniff"
        assert (
            download.headers["content-security-policy"] == "default-src 'none'; sandbox"
        )
        assert download.headers["cache-control"] == "no-store"

        deleted = client.delete(
            f"/api/v1/attachments/{attachment_id}", headers={"Origin": ORIGIN}
        )
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"
        assert deleted.json()["expired"] is True
        assert deleted.json()["has_derived"] is False
        gone = client.get(f"/api/v1/attachments/{attachment_id}/content")
        assert gone.status_code == 410
        assert gone.json()["code"] == "attachment_unavailable"
        assert client.get("/api/v1/attachments/not-a-uuid").status_code == 422
        assert client.get(f"/api/v1/attachments/{uuid4()}").status_code == 404

    other_owner = uuid4()
    other_client = _client(store, other_owner)
    with other_client:
        assert (
            other_client.get(f"/api/v1/attachments/{attachment_id}").status_code == 404
        )


def test_turn_submit_links_attachments_idempotency_and_rejects_reuse() -> None:
    store, owner_id = _store()
    client = _client(store, owner_id)
    headers = {"Origin": ORIGIN}
    with client:
        first = _upload(client, filename="notes.txt", data=b"first document")
        second = _upload(
            client, filename="chart.png", data=png_bytes(), mime="image/png"
        )
        assert first.status_code == 201 and second.status_code == 201
        first_id, second_id = first.json()["id"], second.json()["id"]

        conversation_id = client.get("/api/v1/conversations/active").json()["id"]
        listing = client.get(f"/api/v1/conversations/{conversation_id}/attachments")
        assert listing.status_code == 200
        assert {item["id"] for item in listing.json()["items"]} == {first_id, second_id}

        key = str(uuid4())
        submitted = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": key},
            json={
                "text": "analyze these",
                "speech": False,
                "attachment_ids": [first_id, second_id],
            },
        )
        assert submitted.status_code == 202, submitted.text
        turn_id = submitted.json()["id"]

        messages = client.get("/api/v1/messages").json()["items"]
        user_message = next(item for item in messages if item["role"] == "user")
        assert user_message["turn_id"] == turn_id
        assert {item["id"] for item in user_message["attachments"]} == {
            first_id,
            second_id,
        }
        assert all(item["status"] == "attached" for item in user_message["attachments"])
        assert all(
            item["message_id"] == user_message["id"]
            for item in user_message["attachments"]
        )

        replay = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": key},
            json={
                "text": "analyze these",
                "speech": False,
                "attachment_ids": [first_id, second_id],
            },
        )
        assert replay.status_code == 202
        assert replay.json()["id"] == turn_id

        conflict = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": key},
            json={
                "text": "analyze these",
                "speech": False,
                "attachment_ids": [first_id],
            },
        )
        assert conflict.status_code == 409

        reuse = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={"text": "again", "speech": False, "attachment_ids": [first_id]},
        )
        assert reuse.status_code == 409
        assert reuse.json()["code"] == "attachment_unavailable"
        assert reuse.json()["message"] == "사용할 수 없거나 만료된 첨부 파일입니다."

        too_many = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={
                "text": "too many",
                "speech": False,
                "attachment_ids": [str(uuid4()) for _ in range(9)],
            },
        )
        assert too_many.status_code == 422

        # Attaching a deleted attachment is refused.
        third = _upload(client, filename="later.txt", data=b"later")
        third_id = third.json()["id"]
        client.delete(f"/api/v1/attachments/{third_id}", headers=headers)
        deleted_submit = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={"text": "late", "speech": False, "attachment_ids": [third_id]},
        )
        assert deleted_submit.status_code == 409
        assert deleted_submit.json()["code"] == "attachment_unavailable"

        # Stopping the temporary conversation drops its attachments entirely.
        client.post("/api/v1/ephemeral/stop", headers=headers)
        client.post("/api/v1/ephemeral/start", headers=headers, json={})
        assert client.get(f"/api/v1/attachments/{first_id}").status_code == 404
        fresh = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={"text": "after stop", "speech": False, "attachment_ids": [first_id]},
        )
        assert fresh.status_code == 409


def test_attachment_list_includes_expiry_status() -> None:
    store, owner_id = _store()
    client = _client(store, owner_id)
    with client:
        uploaded = _upload(client, filename="notes.txt", data=b"hello")
        assert uploaded.status_code == 201
        conversation_id = client.get("/api/v1/conversations/active").json()["id"]
        items = client.get(
            f"/api/v1/conversations/{conversation_id}/attachments"
        ).json()["items"]
        assert len(items) == 1
        assert items[0]["status"] == "uploaded"
        assert items[0]["expires_at"] is not None
        assert items[0]["expired"] is False


def test_temporary_conversation_attachments_never_touch_durable_store() -> None:
    owner_id = uuid4()
    ephemeral = EphemeralConversationStore()
    routing = _EphemeralRouting(ephemeral)
    asyncio.run(
        ephemeral.start(
            owner_id, ActiveSnapshot(persona_id=uuid4(), persona_name="Main")
        )
    )
    client = _client(routing, owner_id)
    headers = {"Origin": ORIGIN}
    with client:
        uploaded = _upload(client, filename="secret.txt", data=b"temporary data")
        assert uploaded.status_code == 201, uploaded.text
        attachment_id = uploaded.json()["id"]
        # The temporary store never persists: persistence is reported false.
        assert uploaded.json()["persistence"] is False
        session = asyncio.run(ephemeral.session(owner_id))
        assert session is not None and attachment_id in {
            str(key) for key in session.attachments
        }
        assert (
            client.get(f"/api/v1/attachments/{attachment_id}/content").content
            == b"temporary data"
        )

        stopped = client.post("/api/v1/ephemeral/stop", headers=headers)
        assert stopped.status_code == 200
        assert client.get(f"/api/v1/attachments/{attachment_id}").status_code == 404
        # The upload, listing and deletion never reached the durable store.
        assert not {"create", "list", "delete"} & set(routing.durable_calls)
    assert asyncio.run(ephemeral.session(owner_id)) is None


class _AttachmentErrorChat:
    def __init__(self, error: Exception) -> None:
        self._error = error
        self.conversation_id = uuid4()

    async def active(self, owner_id: UUID):
        del owner_id
        return SimpleNamespace(id=self.conversation_id)

    async def create_attachment(self, *args: Any, **kwargs: Any):
        del args, kwargs
        raise self._error

    async def attachment_content(self, owner_id: UUID, attachment_id: UUID):
        del owner_id, attachment_id
        raise self._error


def test_attachment_storage_unavailable_and_gone_responses() -> None:
    unavailable_chat = _AttachmentErrorChat(
        AttachmentStorageUnavailable("file_storage_unavailable")
    )
    client = _client(unavailable_chat, uuid4())
    with client:
        upload = _upload(client)
        assert upload.status_code == 503
        assert upload.json()["code"] == "storage_unavailable"
        assert upload.json()["message"] == "파일 저장소에 연결할 수 없습니다."
        download = client.get(f"/api/v1/attachments/{uuid4()}/content")
        assert download.status_code == 503
        assert download.json()["code"] == "storage_unavailable"

    gone_chat = _AttachmentErrorChat(AttachmentGone())
    client = _client(gone_chat, uuid4())
    with client:
        upload = _upload(client)
        assert upload.status_code == 410
        assert upload.json()["code"] == "attachment_unavailable"
        assert upload.json()["message"] == "사용할 수 없거나 만료된 첨부 파일입니다."
        download = client.get(f"/api/v1/attachments/{uuid4()}/content")
        assert download.status_code == 410
        assert download.json()["code"] == "attachment_unavailable"
