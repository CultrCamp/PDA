"""0032_active_character.sql

Revision ID: a4d7e2c9f1b6
Revises: c1f4a7d2e9b3
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a4d7e2c9f1b6"
down_revision = "c1f4a7d2e9b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CSI-07 / issue #50: global atomic active character switch with a durable
    # single-writer epoch/generation and idempotent activation receipts.
    op.create_table(
        "active_character",
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey(
                "owner.id", name="active_character_owner_id_fkey"
            ),
            primary_key=True,
        ),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("bundle_version", sa.Integer, nullable=False),
        sa.Column("generation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("epoch", sa.BigInteger, nullable=False),
        sa.Column("version", sa.BigInteger, nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "owner_id"],
            ["character_bundle.id", "character_bundle.owner_id"],
            name="active_character_character_id_owner_id_fkey",
        ),
        sa.CheckConstraint(
            "bundle_version > 0", name="active_character_bundle_version_check"
        ),
        sa.CheckConstraint("epoch >= 1", name="active_character_epoch_check"),
        sa.CheckConstraint("version >= 1", name="active_character_version_check"),
    )
    op.create_table(
        "character_activation",
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("request_hash", sa.LargeBinary, nullable=False),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("bundle_version", sa.Integer, nullable=False),
        sa.Column("generation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("epoch", sa.BigInteger, nullable=False),
        sa.Column("active_version", sa.BigInteger, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint(
            "owner_id", "idempotency_key", name="character_activation_pkey"
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "owner_id"],
            ["character_bundle.id", "character_bundle.owner_id"],
            name="character_activation_character_id_owner_id_fkey",
        ),
        sa.CheckConstraint(
            "octet_length(request_hash) = 32",
            name="character_activation_request_hash_check",
        ),
        sa.CheckConstraint(
            "bundle_version > 0",
            name="character_activation_bundle_version_check",
        ),
        sa.CheckConstraint("epoch >= 1", name="character_activation_epoch_check"),
        sa.CheckConstraint(
            "active_version >= 1",
            name="character_activation_active_version_check",
        ),
    )
    op.execute(
        sa.text(
            "INSERT INTO active_character "
            "(owner_id, character_id, bundle_version, generation_id, epoch, version) "
            "SELECT c.owner_id, c.character_id, cb.version, gen_random_uuid(), 1, 1 "
            "FROM conversation c "
            "JOIN character_bundle cb "
            "ON cb.id = c.character_id AND cb.owner_id = c.owner_id "
            "WHERE c.active = true AND c.character_id IS NOT NULL "
            "ON CONFLICT (owner_id) DO NOTHING"
        )
    )
    op.drop_constraint(
        "realtime_event_type_check", "realtime_event", type_="check"
    )
    op.create_check_constraint(
        "realtime_event_type_check",
        "realtime_event",
        "type IN ('emotion.updated', 'notification.created', "
        "'notification.read', 'notification.ack', 'conversation.changed', "
        "'character.changed')",
    )
    # A character switch cancels queued chat turns with a durable reason code.
    op.drop_constraint("chat_outbox_error_check", "chat_outbox", type_="check")
    op.create_check_constraint(
        "chat_outbox_error_check",
        "chat_outbox",
        "(type = 'chat.failed') = (error_code IS NOT NULL) OR "
        "(type = 'chat.cancelled' AND error_code IS NOT NULL)",
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM realtime_event WHERE type = 'character.changed'")
    )
    # The pre-0032 constraint rejects any error_code on chat.cancelled rows.
    op.execute(
        sa.text(
            "UPDATE chat_outbox SET error_code = NULL "
            "WHERE type = 'chat.cancelled' AND error_code IS NOT NULL"
        )
    )
    op.drop_constraint("chat_outbox_error_check", "chat_outbox", type_="check")
    op.create_check_constraint(
        "chat_outbox_error_check",
        "chat_outbox",
        "(type = 'chat.failed') = (error_code IS NOT NULL)",
    )
    op.drop_constraint(
        "realtime_event_type_check", "realtime_event", type_="check"
    )
    op.create_check_constraint(
        "realtime_event_type_check",
        "realtime_event",
        "type IN ('emotion.updated', 'notification.created', "
        "'notification.read', 'notification.ack', 'conversation.changed')",
    )
    op.drop_table("character_activation")
    op.drop_table("active_character")
