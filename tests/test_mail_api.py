"""Seam: mail account/allowlist API - CRUD, R/W storage, credential redaction, fail-closed allowlist."""

from __future__ import annotations

from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from pda_api.main import create_app

ORIGIN = "http://testserver"


def _client() -> tuple[TestClient, UUID]:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    return TestClient(app, base_url=ORIGIN), owner_id


def _account_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "label": "work",
        "mode": "smtp_imap",
        "smtp": {
            "host": "smtp.example.test",
            "port": 587,
            "tls": True,
            "username": "sender@example.test",
            "password": "smtp-plaintext-secret",
        },
        "imap": {
            "host": "imap.example.test",
            "port": 993,
            "tls": True,
            "username": "sender@example.test",
            "password": "imap-plaintext-secret",
        },
        "access": {"read": True, "write": False},
    }
    body.update(overrides)
    return body


def test_mail_requires_authentication_and_origin() -> None:
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/mail/accounts").status_code == 401
        assert anonymous.post("/api/v1/mail/accounts", json={}).status_code == 401
        assert anonymous.get("/api/v1/mail/allowlist").status_code == 401

    client, _owner = _client()
    with client:
        assert (
            client.post("/api/v1/mail/accounts", json=_account_body()).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/mail/allowlist", json={"address": "a@b.test"}
            ).status_code
            == 403
        )


def test_mail_account_crud_stores_mode_access_and_never_exposes_credentials() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        created = client.post(
            "/api/v1/mail/accounts", json=_account_body(), headers=headers
        )
        assert created.status_code == 201
        body = created.json()
        assert body["mode"] == "smtp_imap"
        assert body["enabled"] is True
        assert body["access"] == {"read": True, "write": False}
        assert body["smtp"]["host"] == "smtp.example.test"
        assert body["smtp"]["username_set"] and body["smtp"]["password_set"]
        assert body["imap"]["username_set"] and body["imap"]["password_set"]
        assert "smtp-plaintext-secret" not in created.text
        assert "imap-plaintext-secret" not in created.text
        account_id = body["id"]

        listed = client.get("/api/v1/mail/accounts")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["items"]] == [account_id]
        assert "smtp-plaintext-secret" not in listed.text

        patched = client.patch(
            f"/api/v1/mail/accounts/{account_id}",
            json={
                "enabled": False,
                "access": {"read": False, "write": True},
                "mode": "smtp",
            },
            headers=headers,
        )
        assert patched.status_code == 200
        updated = patched.json()
        assert updated["enabled"] is False
        assert updated["access"] == {"read": False, "write": True}
        assert updated["mode"] == "smtp"

        deleted = client.delete(f"/api/v1/mail/accounts/{account_id}", headers=headers)
        assert deleted.status_code == 200 and deleted.json() == {"deleted": True}
        assert client.get(f"/api/v1/mail/accounts/{account_id}").status_code == 404


def test_mail_account_mode_validation_and_duplicate_label_conflict() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        missing_imap = client.post(
            "/api/v1/mail/accounts",
            json=_account_body(mode="imap", smtp={"host": None}),
            headers=headers,
        )
        assert missing_imap.status_code == 201

        missing_host = client.post(
            "/api/v1/mail/accounts",
            json=_account_body(label="other", mode="smtp_imap", imap={"host": None}),
            headers=headers,
        )
        assert missing_host.status_code == 422

        duplicate = client.post(
            "/api/v1/mail/accounts", json=_account_body(), headers=headers
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "mail_account_label_conflict"


def test_mail_allowlist_is_normalized_and_rejects_malformed_addresses() -> None:
    client, _owner = _client()
    headers = {"Origin": ORIGIN}
    with client:
        initial = client.get("/api/v1/mail/allowlist")
        assert initial.status_code == 200 and initial.json() == {"addresses": []}

        added = client.post(
            "/api/v1/mail/allowlist",
            json={"address": "  Ops@Example.Test  "},
            headers=headers,
        )
        assert added.status_code == 201
        assert added.json() == {"addresses": ["ops@example.test"]}

        again = client.post(
            "/api/v1/mail/allowlist",
            json={"address": "ops@example.test"},
            headers=headers,
        )
        assert again.json() == {"addresses": ["ops@example.test"]}

        for bad in (
            "Display Name <ops@example.test>",
            "ops@example.test, other@example.test",
            "*@example.test",
        ):
            rejected = client.post(
                "/api/v1/mail/allowlist", json={"address": bad}, headers=headers
            )
            assert rejected.status_code == 422

        removed = client.delete(
            "/api/v1/mail/allowlist",
            params={"address": "OPS@Example.Test"},
            headers=headers,
        )
        assert removed.status_code == 200
        assert removed.json() == {"addresses": []}
