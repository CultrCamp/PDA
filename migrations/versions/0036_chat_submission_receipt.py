"""0036_chat_submission_receipt.sql

Revision ID: f9c2e4a7b1d3
Revises: d4a1e7c9b2f3
Create Date: 2026-12-27

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f9c2e4a7b1d3"
down_revision = "d4a1e7c9b2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #345: owner-scoped submission receipts survive conversation deletion
    # and character switches so idempotent retries never resurrect or cross turns.
    op.create_table(
        "chat_submission",
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", name="chat_submission_owner_id_fkey"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("request_hash", sa.LargeBinary, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint(
            "owner_id", "idempotency_key", name="chat_submission_pkey"
        ),
    )
    # Backfill pre-existing turns so deletion tombstones cover legacy jobs too.
    # Empty request_hash marks a legacy receipt verified through its stored turn.
    op.execute(
        sa.text(
            "INSERT INTO chat_submission "
            "(owner_id, idempotency_key, conversation_id, turn_id, "
            "request_hash, created_at) "
            "SELECT DISTINCT ON (c.owner_id, j.idempotency_key) "
            "c.owner_id, j.idempotency_key, j.conversation_id, j.id, "
            "''::bytea, j.created_at "
            "FROM chat_job j "
            "JOIN conversation c ON c.id = j.conversation_id "
            "ORDER BY c.owner_id, j.idempotency_key, j.created_at, j.id "
            "ON CONFLICT (owner_id, idempotency_key) DO NOTHING"
        )
    )


def downgrade() -> None:
    op.drop_table("chat_submission")
