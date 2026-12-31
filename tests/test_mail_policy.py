"""Seam: mail account model, normalized allowlist, and usage-path policy (ADR-021)."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pda_mail.model import (
    MailAccess,
    MailAccountCreate,
    MailAccountUpdate,
    MailConflict,
    MailMissing,
    normalize_recipient,
)
from pda_mail.policy import (
    MailAccessPolicy,
    MailOperation,
    MailPolicyDenied,
    MailUsage,
    RecipientWhitelist,
)
from pda_mail.service import MailAccountService
from pda_persistence.mail_memory import InMemoryMailStore


def _create(**overrides: object) -> MailAccountCreate:
    data: dict[str, object] = {
        "label": "work",
        "mode": "smtp_imap",
        "smtp": {
            "host": "smtp.example.test",
            "username": "sender@example.test",
            "password": "smtp-secret",
        },
        "imap": {
            "host": "imap.example.test",
            "username": "sender@example.test",
            "password": "imap-secret",
        },
        "access": {"read": True, "write": True},
    }
    data.update(overrides)
    return MailAccountCreate.model_validate(data)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("User@Example.Test", "user@example.test"),
        ("  mixed.case@sub.example.test  ", "mixed.case@sub.example.test"),
        ("a+b@example.test", "a+b@example.test"),
    ],
)
def test_normalize_recipient_lowercases_and_keeps_bare_address(raw, expected):
    assert normalize_recipient(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "Display Name <user@example.test>",
        "user@example.test, other@example.test",
        "user@",
        "@example.test",
        "user@example",
        "user@@example.test",
        "*@example.test",
        "user@*.example.test",
        "user name@example.test",
        "user@example.test;other@example.test",
    ],
)
def test_normalize_recipient_rejects_malformed_or_multi_addresses(raw):
    with pytest.raises(ValueError):
        normalize_recipient(raw)


@pytest.mark.parametrize("mode", ["smtp_imap", "smtp", "imap"])
def test_account_mode_requires_matching_hosts(mode):
    if mode == "smtp":
        _create(mode="smtp", imap={"host": None})
        with pytest.raises(ValidationError):
            _create(mode="smtp", smtp={"host": None})
    elif mode == "imap":
        _create(mode="imap", smtp={"host": None})
        with pytest.raises(ValidationError):
            _create(mode="imap", imap={"host": None})
    else:
        _create(mode="smtp_imap")
        with pytest.raises(ValidationError):
            _create(mode="smtp_imap", imap={"host": None})
        with pytest.raises(ValidationError):
            _create(mode="smtp_imap", smtp={"host": None})


def test_account_service_stores_access_and_never_returns_credentials():
    async def scenario() -> None:
        owner_id = uuid4()
        service = MailAccountService(InMemoryMailStore())
        created = await service.create_account(
            owner_id,
            _create(access={"read": True, "write": False}),
        )
        assert created.access == MailAccess(read=True, write=False)
        assert created.smtp.password_set and created.imap.password_set
        dumped = created.model_dump_json()
        assert "smtp-secret" not in dumped and "imap-secret" not in dumped
        secrets = await service.read_secrets(owner_id, created.id)
        assert secrets.smtp.password == "smtp-secret"
        assert "smtp-secret" not in repr(secrets)

        updated = await service.update_account(
            owner_id,
            created.id,
            MailAccountUpdate(enabled=False, access=MailAccess(read=False, write=True)),
        )
        assert updated.enabled is False
        assert updated.access == MailAccess(read=False, write=True)

        await service.delete_account(owner_id, created.id)
        with pytest.raises(MailMissing):
            await service.get_account(owner_id, created.id)

    asyncio.run(scenario())


def test_account_label_is_unique_per_owner_and_isolated_between_owners():
    async def scenario() -> None:
        service = MailAccountService(InMemoryMailStore())
        owner_a, owner_b = uuid4(), uuid4()
        await service.create_account(owner_a, _create(label="work"))
        with pytest.raises(MailConflict):
            await service.create_account(owner_a, _create(label="work"))
        other = await service.create_account(owner_b, _create(label="work"))
        assert await service.list_accounts(owner_a) != [other]

    asyncio.run(scenario())


def test_allowlist_is_normalized_and_fail_closed_when_empty():
    whitelist = RecipientWhitelist(["Ops@Example.Test", "  billing@example.test "])
    assert whitelist.normalized() == ("billing@example.test", "ops@example.test")
    assert whitelist.allows("OPS@example.test")
    assert not whitelist.allows("intruder@example.test")
    assert whitelist.check(["OPS@example.test", "billing@example.test"]) == (
        "ops@example.test",
        "billing@example.test",
    )

    empty = RecipientWhitelist()
    with pytest.raises(MailPolicyDenied) as denied:
        empty.check(["ops@example.test"])
    assert denied.value.code == "mail_allowlist_empty"
    with pytest.raises(MailPolicyDenied) as denied_unknown:
        whitelist.check(["ops@example.test", "intruder@example.test"])
    assert denied_unknown.value.code == "mail_recipient_not_allowed"


def test_sidechannel_policy_allows_only_send():
    policy = MailAccessPolicy(
        MailUsage.SIDECHANNEL,
        whitelist=RecipientWhitelist(["ops@example.test"]),
    )
    policy.check(MailOperation.SEND)
    assert policy.check_recipients(["ops@example.test"]) == ("ops@example.test",)
    for operation in (
        MailOperation.LIST_ACCOUNTS,
        MailOperation.SEARCH,
        MailOperation.FETCH,
        MailOperation.MARK_READ,
    ):
        with pytest.raises(MailPolicyDenied) as denied:
            policy.check(operation)
        assert denied.value.code == "mail_policy_operation_not_allowed"


def test_sidechannel_send_still_requires_whitelist():
    policy = MailAccessPolicy(MailUsage.SIDECHANNEL)
    with pytest.raises(MailPolicyDenied) as denied:
        policy.check(MailOperation.SEND)
    assert denied.value.code == "mail_allowlist_empty"


def test_mcp_policy_follows_per_account_rw_access():
    whitelist = RecipientWhitelist(["ops@example.test"])
    read_only = MailAccessPolicy(
        MailUsage.MCP,
        access=MailAccess(read=True, write=False),
        mode="imap",
        whitelist=whitelist,
    )
    read_only.check(MailOperation.SEARCH)
    read_only.check(MailOperation.FETCH)
    read_only.check(MailOperation.MARK_READ)
    with pytest.raises(MailPolicyDenied) as denied:
        read_only.check(MailOperation.SEND)
    assert denied.value.code == "mail_policy_write_not_allowed"

    write_only = MailAccessPolicy(
        MailUsage.MCP,
        access=MailAccess(read=False, write=True),
        mode="smtp",
        whitelist=whitelist,
    )
    write_only.check(MailOperation.SEND)
    for operation in (
        MailOperation.SEARCH,
        MailOperation.FETCH,
        MailOperation.MARK_READ,
    ):
        with pytest.raises(MailPolicyDenied) as denied_read:
            write_only.check(operation)
        assert denied_read.value.code == "mail_policy_read_not_allowed"


def test_mcp_policy_checks_mode_enabled_and_whitelist():
    with pytest.raises(MailPolicyDenied) as mode_denied:
        MailAccessPolicy(
            MailUsage.MCP,
            access=MailAccess(read=True, write=True),
            mode="imap",
        ).check(MailOperation.SEND)
    assert mode_denied.value.code == "mail_account_mode_not_supported"

    with pytest.raises(MailPolicyDenied) as disabled:
        MailAccessPolicy(
            MailUsage.MCP,
            access=MailAccess(read=True),
            mode="imap",
            enabled=False,
        ).check(MailOperation.SEARCH)
    assert disabled.value.code == "mail_account_disabled"

    with pytest.raises(MailPolicyDenied) as empty:
        MailAccessPolicy(
            MailUsage.MCP,
            access=MailAccess(read=True, write=True),
            mode="smtp",
        ).check(MailOperation.SEND)
    assert empty.value.code == "mail_allowlist_empty"


def test_service_builds_sidechannel_and_mcp_policies_from_stored_state():
    async def scenario() -> None:
        owner_id = uuid4()
        service = MailAccountService(InMemoryMailStore())
        account = await service.create_account(
            owner_id, _create(access={"read": True, "write": False})
        )
        await service.add_allowlist(owner_id, "Ops@Example.Test")
        assert await service.list_allowlist(owner_id) == ["ops@example.test"]

        sidechannel = await service.policy_for(owner_id, None, MailUsage.SIDECHANNEL)
        assert sidechannel.check_recipients(["ops@example.test"]) == (
            "ops@example.test",
        )
        with pytest.raises(MailPolicyDenied):
            sidechannel.check(MailOperation.SEARCH)

        mcp = await service.policy_for(owner_id, account.id, MailUsage.MCP)
        mcp.check(MailOperation.SEARCH)
        with pytest.raises(MailPolicyDenied) as denied:
            mcp.check(MailOperation.SEND)
        assert denied.value.code == "mail_policy_write_not_allowed"

    asyncio.run(scenario())
