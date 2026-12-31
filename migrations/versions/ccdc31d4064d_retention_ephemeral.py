"""0016_retention_ephemeral.sql

Revision ID: ccdc31d4064d
Revises: 4c5f3710b6e0
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ccdc31d4064d"
down_revision = "4c5f3710b6e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-10 / ADR-005: owner-selected original text retention, conversation archive,
    # and deletion propagation for memory/conversation originals.
    # Ephemeral conversations are never inserted into these tables.
    op.create_table(
        "retention_policy",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("retention_days", sa.Integer, nullable=False),
        sa.Column("archive_days", sa.Integer, nullable=True),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "retention_days BETWEEN 1 AND 3650", name="retention_policy_retention_days_check"
        ),
        sa.CheckConstraint(
            "archive_days IS NULL OR archive_days BETWEEN 1 AND 3650",
            name="retention_policy_archive_days_check",
        ),
        sa.CheckConstraint("version > 0", name="retention_policy_version_check"),
    )
    op.add_column(
        "conversation",
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'open'")),
    )
    op.create_check_constraint(
        "conversation_status_check",
        "conversation",
        "status IN ('open', 'archived')",
    )
    op.add_column(
        "conversation", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "conversation",
        sa.Column(
            "retention_policy_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("retention_policy.id"),
            nullable=True,
        ),
    )
    # Original text TTL: expired rows keep only the row identity and timestamps so
    # memory provenance stays minimal and non-identifying.
    op.add_column(
        "message", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "message", sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.alter_column("message", "content_cipher", nullable=True)
    op.alter_column("message", "key_version", nullable=True)
    op.create_check_constraint(
        "message_expiry_pair",
        "message",
        "(content_cipher IS NULL) = (expired_at IS NOT NULL) "
        "AND (key_version IS NULL) = (expired_at IS NOT NULL)",
    )
    op.create_index(
        "message_expires_at",
        "message",
        ["expires_at"],
        postgresql_where=sa.text("expired_at IS NULL"),
    )
    # Deletion propagation outbox (memory/conversation/message deletions).
    op.create_table(
        "outbox",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("topic", sa.Text, nullable=False),
        sa.Column("entity_type", sa.Text, nullable=False),
        sa.Column("entity_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.literal_column("'{}'::jsonb"),
        ),
        sa.Column(
            "schema_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "retry_state", sa.Text, nullable=False, server_default=sa.text("'pending'")
        ),
    )
    op.create_index(
        "outbox_unpublished",
        "outbox",
        ["created_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.create_index("outbox_entity", "outbox", ["entity_type", "entity_id"])
    op.drop_constraint(
        "deletion_tombstone_entity_type_check", "deletion_tombstone", type_="check"
    )
    op.create_check_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        "entity_type IN ('memory', 'conversation', 'message')",
    )


def downgrade() -> None:
    op.drop_table("outbox")
    op.drop_index("message_expires_at", table_name="message")
    op.drop_constraint("message_expiry_pair", "message", type_="check")
    op.alter_column("message", "key_version", nullable=False)
    op.alter_column("message", "content_cipher", nullable=False)
    op.drop_column("message", "expired_at")
    op.drop_column("message", "expires_at")
    op.drop_column("conversation", "retention_policy_id")
    op.drop_column("conversation", "archived_at")
    op.drop_constraint("conversation_status_check", "conversation", type_="check")
    op.drop_column("conversation", "status")
    op.drop_table("retention_policy")
