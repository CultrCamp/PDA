"""0019_mail_accounts.sql

Revision ID: 6d80da5e79c0
Revises: 718eca4e8d8b
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "6d80da5e79c0"
down_revision = "718eca4e8d8b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Phase 5 / FR-11, FR-16, FR-18 / ADR-021 / DATA_MODEL 2.5
    # Mail accounts, per-account R/W access, encrypted SMTP/IMAP credentials,
    # and the normalized recipient allowlist shared by every send path.
    op.create_table(
        "mail_account",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("access_read", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column(
            "access_write", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.Column("smtp_host", sa.Text, nullable=True),
        sa.Column("smtp_port", sa.Integer, nullable=True),
        sa.Column("smtp_tls", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("smtp_username_cipher", sa.LargeBinary, nullable=True),
        sa.Column("smtp_username_key_version", sa.Integer, nullable=True),
        sa.Column("smtp_password_cipher", sa.LargeBinary, nullable=True),
        sa.Column("smtp_password_key_version", sa.Integer, nullable=True),
        sa.Column("imap_host", sa.Text, nullable=True),
        sa.Column("imap_port", sa.Integer, nullable=True),
        sa.Column("imap_tls", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("imap_username_cipher", sa.LargeBinary, nullable=True),
        sa.Column("imap_username_key_version", sa.Integer, nullable=True),
        sa.Column("imap_password_cipher", sa.LargeBinary, nullable=True),
        sa.Column("imap_password_key_version", sa.Integer, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "label", name="mail_account_owner_id_label_key"),
        sa.UniqueConstraint("id", "owner_id", name="mail_account_id_owner_id_key"),
        sa.CheckConstraint("length(label) > 0", name="mail_account_label_check"),
        sa.CheckConstraint(
            "mode IN ('smtp_imap', 'smtp', 'imap')", name="mail_account_mode_check"
        ),
        sa.CheckConstraint(
            "smtp_port IS NULL OR (smtp_port > 0 AND smtp_port <= 65535)",
            name="mail_account_smtp_port_check",
        ),
        sa.CheckConstraint(
            "smtp_username_key_version IS NULL OR smtp_username_key_version > 0",
            name="mail_account_smtp_username_key_version_check",
        ),
        sa.CheckConstraint(
            "smtp_password_key_version IS NULL OR smtp_password_key_version > 0",
            name="mail_account_smtp_password_key_version_check",
        ),
        sa.CheckConstraint(
            "imap_port IS NULL OR (imap_port > 0 AND imap_port <= 65535)",
            name="mail_account_imap_port_check",
        ),
        sa.CheckConstraint(
            "imap_username_key_version IS NULL OR imap_username_key_version > 0",
            name="mail_account_imap_username_key_version_check",
        ),
        sa.CheckConstraint(
            "imap_password_key_version IS NULL OR imap_password_key_version > 0",
            name="mail_account_imap_password_key_version_check",
        ),
        sa.CheckConstraint(
            "mode <> 'smtp_imap' OR (smtp_host IS NOT NULL AND imap_host IS NOT NULL)",
            name="mail_account_check",
        ),
        sa.CheckConstraint(
            "mode <> 'smtp' OR smtp_host IS NOT NULL", name="mail_account_check1"
        ),
        sa.CheckConstraint(
            "mode <> 'imap' OR imap_host IS NOT NULL", name="mail_account_check2"
        ),
        sa.CheckConstraint(
            "(smtp_username_cipher IS NULL) = (smtp_username_key_version IS NULL)",
            name="mail_account_check3",
        ),
        sa.CheckConstraint(
            "(smtp_password_cipher IS NULL) = (smtp_password_key_version IS NULL)",
            name="mail_account_check4",
        ),
        sa.CheckConstraint(
            "(imap_username_cipher IS NULL) = (imap_username_key_version IS NULL)",
            name="mail_account_check5",
        ),
        sa.CheckConstraint(
            "(imap_password_cipher IS NULL) = (imap_password_key_version IS NULL)",
            name="mail_account_check6",
        ),
    )
    op.create_index(
        "mail_account_owner", "mail_account", ["owner_id", "created_at", "id"]
    )
    op.create_table(
        "mail_recipient_allowlist",
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("address", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("owner_id", "address"),
        sa.CheckConstraint(
            "length(address) > 0 AND address = lower(address)",
            name="mail_recipient_allowlist_address_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("mail_recipient_allowlist")
    op.drop_table("mail_account")
