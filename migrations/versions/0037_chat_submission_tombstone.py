"""0037_chat_submission_tombstone.sql

Revision ID: b8e4f1a6c2d9
Revises: f9c2e4a7b1d3
Create Date: 2026-12-27

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b8e4f1a6c2d9"
down_revision = "f9c2e4a7b1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #345 follow-up: conversation deletion scrubs the derived plaintext
    # hash and references while keeping the (owner_id, idempotency_key) tombstone.
    op.alter_column("chat_submission", "conversation_id", nullable=True)
    op.alter_column("chat_submission", "turn_id", nullable=True)
    op.execute(
        sa.text(
            "UPDATE chat_submission "
            "SET request_hash = ''::bytea, conversation_id = NULL, turn_id = NULL "
            "WHERE conversation_id IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM conversation "
            "WHERE conversation.id = chat_submission.conversation_id)"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM chat_submission "
            "WHERE conversation_id IS NULL OR turn_id IS NULL"
        )
    )
    op.alter_column("chat_submission", "turn_id", nullable=False)
    op.alter_column("chat_submission", "conversation_id", nullable=False)
