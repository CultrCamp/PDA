"""0006_auth.sql

Revision ID: 378bdc3d3ee9
Revises: 9c31aa5d55a6
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "378bdc3d3ee9"
down_revision = "9c31aa5d55a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_state",
        sa.Column("singleton", sa.Boolean, primary_key=True, server_default=sa.text("true")),
        sa.Column("state", postgresql.JSONB, nullable=False),
        sa.CheckConstraint("singleton", name="auth_state_singleton_check"),
        sa.CheckConstraint("state->>'schema_version' = '1'", name="auth_state_state_check"),
    )
    op.execute("INSERT INTO auth_state(state) VALUES('{\"schema_version\": 1}'::jsonb)")
    op.create_table(
        "auth_audit",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("event", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("session_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("target_id", sa.String(128), nullable=True),
        sa.Column("status_code", sa.Integer, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.CheckConstraint("outcome IN ('ok','denied')", name="auth_audit_outcome_check"),
        sa.CheckConstraint(
            "status_code BETWEEN 100 AND 599", name="auth_audit_status_code_check"
        ),
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON auth_audit FROM PUBLIC")


def downgrade() -> None:
    op.drop_table("auth_audit")
    op.drop_table("auth_state")
