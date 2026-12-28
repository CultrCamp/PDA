"""0039_chat_outbox_stream_seq.sql

Revision ID: d9e3a5f7b2c4
Revises: c7a9e2d4f6b1
Create Date: 2026-12-28

"""

from __future__ import annotations

from alembic import op

revision = "d9e3a5f7b2c4"
down_revision = "c7a9e2d4f6b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "chat_outbox_stream_seq",
        "chat_outbox",
        ["stream_id", "seq"],
    )


def downgrade() -> None:
    op.drop_index("chat_outbox_stream_seq", table_name="chat_outbox")
