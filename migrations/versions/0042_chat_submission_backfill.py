"""0042_chat_submission_backfill.sql

Revision ID: e5b1d7f3a9c2
Revises: a7c3e9d1f5b8
Create Date: 2026-12-29

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e5b1d7f3a9c2"
down_revision = "a7c3e9d1f5b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #381: databases that applied 0036 still hold legacy chat_job rows
    # without receipts. Backfill them with the empty request_hash sentinel,
    # preserving existing receipts and tombstones.
    #
    # chat_submission's PK is (owner_id, idempotency_key), while a legacy
    # chat_job idempotency key may repeat across conversations/turns for the
    # same owner. DISTINCT ON picks the earliest job per (owner, key) so the
    # insert cannot violate the PK. Any remaining legacy keys are still
    # covered because delete_conversation writes tombstones for all leftover
    # legacy keys, not only the receipt's turn_id.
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
    # Remove backfilled receipts for turns that still exist so legacy replay
    # falls back to chat_job again. Keep scrubbed tombstones (turn_id IS NULL):
    # deleting them would allow deleted conversations to be resurrected.
    op.execute(
        sa.text(
            "DELETE FROM chat_submission s "
            "USING chat_job j "
            "WHERE s.request_hash = ''::bytea "
            "AND s.turn_id = j.id "
            "AND s.conversation_id = j.conversation_id"
        )
    )
