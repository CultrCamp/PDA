"""0028_jobs_and_agent_runs.sql

Revision ID: d4a9b2e7f1c8
Revises: c3f8a1d6e4b7
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "d4a9b2e7f1c8"
down_revision = "c3f8a1d6e4b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-02/FR-07/FR-08 / issue #30: durable priority jobs, attempts, agent runs,
    # inbox deduplication, and outbox trace correlation.
    op.add_column(
        "outbox",
        sa.Column("trace_id", sa.UUID(as_uuid=True), nullable=True),
    )
    op.execute(
        sa.text("UPDATE outbox SET trace_id = gen_random_uuid() WHERE trace_id IS NULL")
    )
    op.alter_column(
        "outbox",
        "trace_id",
        existing_type=sa.UUID(as_uuid=True),
        nullable=False,
    )
    op.create_index("outbox_trace", "outbox", ["trace_id"])

    op.execute(sa.text("CREATE SEQUENCE job_sequence_seq"))

    op.create_table(
        "job",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("trace_id", sa.Text, nullable=True),
        sa.Column("parent_job_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("origin_character_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "scope_kind",
            sa.Text,
            nullable=False,
            server_default=sa.text("'owner_shared'"),
        ),
        sa.Column("bundle_version", sa.Integer, nullable=True),
        sa.Column("generation_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("priority_base", sa.Integer, nullable=False),
        sa.Column("priority_effective", sa.Integer, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("request_hash", sa.Text, nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer, nullable=False),
        sa.Column("lease_owner", sa.Text, nullable=True),
        sa.Column(
            "lease_epoch", sa.BigInteger, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=True),
        sa.Column("budget", JSONB, nullable=True),
        sa.Column(
            "usage",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("checkpoint_ref", sa.Text, nullable=True),
        sa.Column(
            "payload",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("payload_ref", sa.Text, nullable=True),
        sa.Column("last_error_code", sa.Text, nullable=True),
        sa.Column("request_id", sa.Text, nullable=True),
        sa.Column("paused_reason", sa.Text, nullable=True),
        sa.Column("cancel_reason", sa.Text, nullable=True),
        sa.Column("result_ref", sa.Text, nullable=True),
        sa.Column("sequence", sa.BigInteger, nullable=False),
        sa.Column(
            "version", sa.BigInteger, nullable=False, server_default=sa.text("1")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["owner.id"], name="job_owner_id_fkey"),
        sa.ForeignKeyConstraint(
            ["parent_job_id"], ["job.id"], name="job_parent_job_id_fkey"
        ),
        sa.UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="job_owner_id_idempotency_key_key",
        ),
        sa.UniqueConstraint("sequence", name="job_sequence_key"),
        sa.CheckConstraint(
            "scope_kind IN ('owner_shared', 'character')",
            name="job_scope_kind_check",
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'paused', 'retry_wait', "
            "'cancel_pending', 'cancelled', 'succeeded', 'failed', 'dead_letter')",
            name="job_state_check",
        ),
        sa.CheckConstraint(
            "priority_base BETWEEN 0 AND 6", name="job_priority_base_check"
        ),
        sa.CheckConstraint(
            "priority_effective BETWEEN 0 AND 6", name="job_priority_effective_check"
        ),
        sa.CheckConstraint(
            "priority_effective <= priority_base", name="job_priority_order_check"
        ),
        sa.CheckConstraint(
            "priority_effective >= 1 OR priority_base = 0",
            name="job_priority_aging_check",
        ),
        sa.CheckConstraint(
            "(state IN ('running', 'cancel_pending')) = "
            "(lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
            name="job_lease_state_check",
        ),
        sa.CheckConstraint("attempts >= 0", name="job_attempts_check"),
        sa.CheckConstraint("max_attempts >= 1", name="job_max_attempts_check"),
        sa.CheckConstraint("lease_epoch >= 0", name="job_lease_epoch_check"),
        sa.CheckConstraint("version > 0", name="job_version_check"),
        sa.CheckConstraint(
            "budget IS NULL OR jsonb_typeof(budget) = 'object'",
            name="job_budget_check",
        ),
        sa.CheckConstraint("jsonb_typeof(usage) = 'object'", name="job_usage_check"),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="job_payload_check"
        ),
        sa.CheckConstraint(
            "parent_job_id IS NULL OR parent_job_id <> id",
            name="job_parent_not_self_check",
        ),
    )
    op.create_index(
        "job_claim",
        "job",
        ["owner_id", "state", "priority_effective", "sequence"],
        postgresql_where=sa.text("state IN ('queued', 'retry_wait')"),
    )
    op.create_index("job_owner_state", "job", ["owner_id", "state"])
    op.create_index(
        "job_lease",
        "job",
        ["lease_until"],
        postgresql_where=sa.text("state IN ('running', 'cancel_pending')"),
    )
    op.create_index(
        "job_parent",
        "job",
        ["parent_job_id"],
        postgresql_where=sa.text("parent_job_id IS NOT NULL"),
    )

    op.create_table(
        "job_attempt",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_no", sa.Integer, nullable=False),
        sa.Column("worker_id", sa.Text, nullable=False),
        sa.Column("lease_epoch", sa.BigInteger, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column(
            "usage",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["job.id"],
            name="job_attempt_job_id_fkey",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "job_id", "attempt_no", name="job_attempt_job_id_attempt_no_key"
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'cancelled', 'paused', "
            "'unknown')",
            name="job_attempt_status_check",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (ended_at IS NULL)",
            name="job_attempt_running_check",
        ),
        sa.CheckConstraint("attempt_no >= 1", name="job_attempt_attempt_no_check"),
        sa.CheckConstraint("lease_epoch >= 1", name="job_attempt_lease_epoch_check"),
        sa.CheckConstraint(
            "jsonb_typeof(usage) = 'object'", name="job_attempt_usage_check"
        ),
    )

    op.create_table(
        "agent_run",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("trace_id", sa.Text, nullable=False),
        sa.Column("job_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("prompt_version", sa.Integer, nullable=False),
        sa.Column("prompt_hash", sa.Text, nullable=False),
        sa.Column(
            "input_refs",
            JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("sanitized_result", JSONB, nullable=True),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column("provider_request_id", sa.Text, nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["job.id"],
            name="agent_run_job_id_fkey",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "role IN ('main', 'infrastructure', 'secretary', 'research', "
            "'memory', 'emotion', 'proactive')",
            name="agent_run_role_check",
        ),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed', 'cancelled')",
            name="agent_run_status_check",
        ),
        sa.CheckConstraint(
            "(status = 'started') = (ended_at IS NULL)",
            name="agent_run_ended_check",
        ),
        sa.CheckConstraint(
            "prompt_version >= 1", name="agent_run_prompt_version_check"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(input_refs) = 'array'", name="agent_run_input_refs_check"
        ),
    )
    op.create_index("agent_run_job", "agent_run", ["job_id"])
    op.create_index("agent_run_trace", "agent_run", ["trace_id"])
    op.create_index(
        "agent_run_provider_request",
        "agent_run",
        ["provider_request_id"],
        postgresql_where=sa.text("provider_request_id IS NOT NULL"),
    )

    op.create_table(
        "inbox_consumption",
        sa.Column("consumer", sa.Text, nullable=False),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("consumer", "event_id"),
    )


def downgrade() -> None:
    op.drop_table("inbox_consumption")
    op.drop_index("agent_run_provider_request", table_name="agent_run")
    op.drop_index("agent_run_trace", table_name="agent_run")
    op.drop_index("agent_run_job", table_name="agent_run")
    op.drop_table("agent_run")
    op.drop_table("job_attempt")
    op.drop_index("job_parent", table_name="job")
    op.drop_index("job_lease", table_name="job")
    op.drop_index("job_owner_state", table_name="job")
    op.drop_index("job_claim", table_name="job")
    op.drop_table("job")
    op.execute(sa.text("DROP SEQUENCE job_sequence_seq"))
    op.drop_index("outbox_trace", table_name="outbox")
    op.drop_column("outbox", "trace_id")
