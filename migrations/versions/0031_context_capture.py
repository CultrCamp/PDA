"""0031_context_capture.sql

Revision ID: c1f4a7d2e9b3
Revises: e7c4a9b2d1f6
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c1f4a7d2e9b3"
down_revision = "e7c4a9b2d1f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADR-032 / FR-13 / issue #195: encrypted debug context capture at the
    # single LLM Gateway boundary. Components are stored encrypted with a
    # per-record data key wrapped by the versioned chat master key.
    op.create_table(
        "context_capture",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stream_kind", sa.Text, nullable=False),
        sa.Column("stream_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("turn_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("provider_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("provider_key", sa.Text, nullable=True),
        sa.Column("core_prompt_version", sa.Integer, nullable=False),
        sa.Column("prompt_hash", sa.Text, nullable=False),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("character_name", sa.Text, nullable=True),
        sa.Column("bundle_version", sa.Integer, nullable=True),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "input_tokens", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "output_tokens", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "total_tokens", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "usage_measured",
            sa.Boolean,
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("pricing_version", sa.Integer, nullable=True),
        sa.Column("components_cipher", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column(
            "recalled_memory_ids",
            postgresql.ARRAY(sa.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "stream_kind IN ('conversation', 'agentic_task_run')",
            name="context_capture_stream_kind_check",
        ),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'cancelled')",
            name="context_capture_outcome_check",
        ),
        sa.CheckConstraint(
            "core_prompt_version > 0",
            name="context_capture_core_prompt_version_check",
        ),
        sa.CheckConstraint(
            "length(prompt_hash) > 0", name="context_capture_prompt_hash_check"
        ),
        sa.CheckConstraint("length(model) > 0", name="context_capture_model_check"),
        sa.CheckConstraint(
            "input_tokens >= 0", name="context_capture_input_tokens_check"
        ),
        sa.CheckConstraint(
            "output_tokens >= 0", name="context_capture_output_tokens_check"
        ),
        sa.CheckConstraint(
            "total_tokens >= 0", name="context_capture_total_tokens_check"
        ),
        sa.CheckConstraint("key_version > 0", name="context_capture_key_version_check"),
        sa.CheckConstraint(
            "error_code IS NULL OR length(error_code) > 0",
            name="context_capture_error_code_check",
        ),
    )
    op.create_index(
        "context_capture_owner_stream",
        "context_capture",
        ["owner_id", "stream_kind", "stream_id", "started_at"],
    )
    op.create_index(
        "context_capture_owner_started",
        "context_capture",
        ["owner_id", "started_at"],
    )
    op.create_index(
        "context_capture_owner_request",
        "context_capture",
        ["owner_id", "request_id"],
    )
    op.create_index(
        "context_capture_memory_ids",
        "context_capture",
        ["recalled_memory_ids"],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("context_capture_memory_ids", table_name="context_capture")
    op.drop_index("context_capture_owner_request", table_name="context_capture")
    op.drop_index("context_capture_owner_started", table_name="context_capture")
    op.drop_index("context_capture_owner_stream", table_name="context_capture")
    op.drop_table("context_capture")
