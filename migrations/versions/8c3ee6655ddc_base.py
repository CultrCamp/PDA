"""0001_base.sql

Revision ID: 8c3ee6655ddc
Revises:
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "8c3ee6655ddc"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "owner",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("singleton", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("singleton", name="owner_singleton_key"),
        sa.CheckConstraint("singleton", name="owner_singleton_check"),
    )


def downgrade() -> None:
    op.drop_table("owner")
