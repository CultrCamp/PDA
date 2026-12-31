"""0030_realtime_event_stream.sql

Revision ID: e7c4a9b2d1f6
Revises: d4a9b2e7f1c8
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e7c4a9b2d1f6"
down_revision = "d4a9b2e7f1c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # issue #32: per-owner realtime event stream with monotonic sequence numbers
    # and optional deduplication keys.
    op.add_column(
        "owner",
        sa.Column(
            "event_sequence",
            sa.BigInteger,
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_check_constraint(
        "owner_event_sequence_check",
        "owner",
        "event_sequence >= 0",
    )

    op.create_table(
        "realtime_event",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.BigInteger, nullable=False),
        sa.Column(
            "schema_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("stream_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "payload",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("dedup_key", sa.Text, nullable=True),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["owner.id"],
            name="realtime_event_owner_id_fkey",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("owner_id", "seq", name="realtime_event_owner_id_seq_key"),
        sa.CheckConstraint(
            "schema_version = 1", name="realtime_event_schema_version_check"
        ),
        sa.CheckConstraint(
            "type IN ('emotion.updated', 'notification.created', "
            "'notification.read', 'notification.ack', 'conversation.changed')",
            name="realtime_event_type_check",
        ),
        sa.CheckConstraint("seq >= 1", name="realtime_event_seq_check"),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="realtime_event_payload_check"
        ),
        sa.CheckConstraint(
            "dedup_key IS NULL OR length(dedup_key) > 0",
            name="realtime_event_dedup_key_check",
        ),
    )
    op.create_index(
        "realtime_event_owner_dedup",
        "realtime_event",
        ["owner_id", "type", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL"),
    )
    op.create_index(
        "realtime_event_owner_occurred",
        "realtime_event",
        ["owner_id", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_index("realtime_event_owner_occurred", table_name="realtime_event")
    op.drop_index("realtime_event_owner_dedup", table_name="realtime_event")
    op.drop_table("realtime_event")
    op.drop_constraint("owner_event_sequence_check", "owner", type_="check")
    op.drop_column("owner", "event_sequence")
