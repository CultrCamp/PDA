"""Mail source authorization against the current account settings (ADR-021)."""

import asyncio
from uuid import uuid4

import pytest

from pda_api.mail_policy import MailPolicyBridge
from pda_mail.model import (
    MailAccess,
    MailAccountCreate,
    MailAccountUpdate,
    MailEndpointCreate,
    MailEndpointUpdate,
)
from pda_mail.service import MailAccountService
from pda_mcp.sources.config import Target
from pda_persistence.mail_memory import InMemoryMailStore
from pda_security.tools import ToolError


@pytest.fixture
def mailbox():
    owner = uuid4()
    service = MailAccountService(InMemoryMailStore())
    account = asyncio.run(
        service.create_account(
            owner,
            MailAccountCreate(
                label="work",
                mode="imap",
                access=MailAccess(read=True),
                imap=MailEndpointCreate(
                    host="imap.example.test", username="user", password="sample"
                ),
            ),
        )
    )
    target = Target(
        endpoint="imaps://imap.example.test",
        address="192.0.2.1",
        token="sample",
        options={"username": "user", "read": "true"},
    )
    return MailPolicyBridge(service), owner, account.id, target


@pytest.mark.parametrize("name", ["mail.read", "mail.search"])
def test_read_policy_rechecked_after_revocation(mailbox, name):
    bridge, owner, account, target = mailbox
    asyncio.run(bridge.authorize_read(owner, account, name, target))
    asyncio.run(
        bridge.service.update_account(
            owner, account, MailAccountUpdate(access=MailAccess())
        )
    )
    with pytest.raises(ToolError, match="mail_policy_read_not_allowed"):
        asyncio.run(bridge.authorize_read(owner, account, name, target))


@pytest.mark.parametrize(
    "patch",
    [
        MailEndpointUpdate(host="other.example.test"),
        MailEndpointUpdate(port=999),
        MailEndpointUpdate(tls=False),
        MailEndpointUpdate(username="other"),
        MailEndpointUpdate(password="rotated"),
        MailEndpointUpdate(clear_credentials=True),
    ],
)
def test_changed_account_rejects_old_source_profile(mailbox, patch):
    bridge, owner, account, target = mailbox
    asyncio.run(
        bridge.service.update_account(owner, account, MailAccountUpdate(imap=patch))
    )
    with pytest.raises(ToolError, match="^mail_account_access_denied$"):
        asyncio.run(bridge.authorize_read(owner, account, "mail.read", target))


@pytest.mark.parametrize("options", [{"username": "user"}, {"read": "true"}])
def test_incomplete_source_profile_denied(mailbox, options):
    bridge, owner, account, target = mailbox
    with pytest.raises(ToolError, match="^mail_account_access_denied$"):
        asyncio.run(
            bridge.authorize_read(
                owner,
                account,
                "mail.search",
                target.model_copy(update={"options": options}),
            )
        )
