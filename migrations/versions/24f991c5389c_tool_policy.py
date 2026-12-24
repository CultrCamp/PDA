"""0007_tool_policy.sql

Revision ID: 24f991c5389c
Revises: 378bdc3d3ee9
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "24f991c5389c"
down_revision = "378bdc3d3ee9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_call",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("state", postgresql.JSONB, nullable=False),
        sa.UniqueConstraint(
            "owner_id", "idempotency_key", name="tool_call_owner_id_idempotency_key_key"
        ),
        sa.CheckConstraint(
            "state ? 'schema_version' AND state->>'schema_version' = '1'",
            name="tool_call_state_check",
        ),
        sa.CheckConstraint("(state->>'id')::uuid = id", name="tool_call_check"),
        sa.CheckConstraint(
            "(state#>>'{principal,owner_id}')::uuid = owner_id",
            name="tool_call_check1",
        ),
        sa.CheckConstraint(
            "(state->>'idempotency_key')::uuid = idempotency_key",
            name="tool_call_check2",
        ),
    )
    op.create_table(
        "tool_audit",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "call_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("tool_call.id"),
            nullable=True,
        ),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("event", sa.Text, nullable=False),
        sa.Column("record", postgresql.JSONB, nullable=False),
        sa.CheckConstraint(
            "record->>'schema_version' = '1'", name="tool_audit_record_check"
        ),
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON tool_audit FROM PUBLIC")


def downgrade() -> None:
    op.drop_table("tool_audit")
    op.drop_table("tool_call")
