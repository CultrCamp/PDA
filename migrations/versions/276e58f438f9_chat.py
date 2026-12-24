"""0004_chat.sql

Revision ID: 276e58f438f9
Revises: 7bfa25c8f5ae
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "276e58f438f9"
down_revision = "7bfa25c8f5ae"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversation",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("persona_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "message_sequence",
            sa.BigInteger,
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "event_sequence", sa.BigInteger, nullable=False, server_default=sa.text("0")
        ),
        sa.ForeignKeyConstraint(
            ["persona_id", "owner_id"],
            ["persona.id", "persona.owner_id"],
            name="conversation_persona_id_owner_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "persona_id"],
            ["character_bundle.id", "character_bundle.persona_id"],
            name="conversation_character_id_persona_id_fkey",
        ),
    )
    op.create_index(
        "conversation_active_singleton",
        "conversation",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "chat_job",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("conversation.id"),
            nullable=False,
        ),
        sa.Column("input_sequence", sa.BigInteger, nullable=False),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column(
            "checkpoint", sa.Text, nullable=False, server_default=sa.text("'admitted'")
        ),
        sa.Column(
            "cancel_requested", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.Column("lease_owner", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "conversation_id",
            "idempotency_key",
            name="chat_job_conversation_id_idempotency_key_key",
        ),
        sa.UniqueConstraint("id", "conversation_id", name="chat_job_id_conversation_id_key"),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="chat_job_state_check",
        ),
        sa.CheckConstraint(
            "checkpoint IN ('admitted', 'provider_started', 'terminal')",
            name="chat_job_checkpoint_check",
        ),
        sa.CheckConstraint(
            "(state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
            name="chat_job_check",
        ),
    )
    op.create_index(
        "chat_job_pending",
        "chat_job",
        ["conversation_id", "input_sequence"],
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.create_index(
        "chat_job_single_running",
        "chat_job",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_table(
        "chat_attempt",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "job_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("chat_job.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("worker_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
    )
    op.create_table(
        "message",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("conversation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("sequence", sa.BigInteger, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("content_cipher", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.UniqueConstraint(
            "conversation_id", "sequence", name="message_conversation_id_sequence_key"
        ),
        sa.UniqueConstraint("turn_id", "role", name="message_turn_id_role_key"),
        sa.ForeignKeyConstraint(
            ["turn_id", "conversation_id"],
            ["chat_job.id", "chat_job.conversation_id"],
            name="message_turn_id_conversation_id_fkey",
        ),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="message_role_check"),
    )
    op.create_table(
        "chat_outbox",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("conversation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("stream_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.BigInteger, nullable=False),
        sa.Column(
            "schema_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("content_cipher", sa.LargeBinary, nullable=True),
        sa.Column("key_version", sa.Integer, nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.UniqueConstraint(
            "conversation_id", "seq", name="chat_outbox_conversation_id_seq_key"
        ),
        sa.ForeignKeyConstraint(
            ["stream_id", "conversation_id"],
            ["chat_job.id", "chat_job.conversation_id"],
            name="chat_outbox_stream_id_conversation_id_fkey",
        ),
        sa.CheckConstraint("schema_version = 1", name="chat_outbox_schema_version_check"),
        sa.CheckConstraint(
            "type IN ('chat.queued', 'chat.started', 'chat.delta', 'chat.completed', "
            "'chat.failed', 'chat.cancelled')",
            name="chat_outbox_type_check",
        ),
        sa.CheckConstraint(
            "(content_cipher IS NULL) = (key_version IS NULL)",
            name="chat_outbox_key_check",
        ),
        sa.CheckConstraint(
            "(type = 'chat.delta') = (content_cipher IS NOT NULL)",
            name="chat_outbox_content_check",
        ),
        sa.CheckConstraint(
            "(type = 'chat.failed') = (error_code IS NOT NULL)",
            name="chat_outbox_error_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("chat_outbox")
    op.drop_table("message")
    op.drop_table("chat_attempt")
    op.drop_table("chat_job")
    op.drop_table("conversation")
