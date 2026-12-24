"""0005_worker_heartbeat.sql

Revision ID: 9c31aa5d55a6
Revises: 276e58f438f9
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "9c31aa5d55a6"
down_revision = "276e58f438f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeat",
        sa.Column("role", sa.Text, primary_key=True),
        sa.Column("instance_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column(
            "schema_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.CheckConstraint("role = 'agent'", name="worker_heartbeat_role_check"),
        sa.CheckConstraint(
            "status IN ('ready', 'blocked')", name="worker_heartbeat_status_check"
        ),
        sa.CheckConstraint("schema_version = 1", name="worker_heartbeat_schema_version_check"),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeat")
