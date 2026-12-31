"""0002_providers.sql

Revision ID: 82fb073bda77
Revises: 8c3ee6655ddc
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "82fb073bda77"
down_revision = "8c3ee6655ddc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "secret_ref",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("logical_ref", sa.Text, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column("secret_cipher", sa.LargeBinary, nullable=False),
        sa.Column(
            "rotated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "owner_id", "logical_ref", name="secret_ref_owner_id_logical_ref_key"
        ),
        sa.CheckConstraint("key_version > 0", name="secret_ref_key_version_check"),
    )
    op.create_table(
        "provider",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("provider_key", sa.Text, nullable=False),
        sa.Column("adapter_type", sa.Text, nullable=False),
        sa.Column("endpoint", sa.Text, nullable=False),
        sa.Column("model_or_voice", sa.Text, nullable=True),
        sa.Column(
            "secret_ref_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("secret_ref.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("key_scope_hash", sa.Text, nullable=True),
        sa.Column(
            "max_concurrent_requests",
            sa.Integer,
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "capability",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.literal_column("""'{"schema_version": 1}'::jsonb"""),
        ),
        sa.Column(
            "capabilities",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY['llm']::text[]"),
        ),
        sa.Column(
            "capability_models",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.literal_column("""'{"schema_version": 1, "models": {}}'::jsonb"""),
        ),
        sa.Column(
            "capability_speech_options",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.literal_column(
                """'{"schema_version":1,"stt":null,"tts":null}'::jsonb"""
            ),
        ),
        sa.Column(
            "timeout_seconds",
            sa.Float,
            nullable=False,
            server_default=sa.text("60.0"),
        ),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("allow_fallback", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("fallback_order", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("policy_version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("owner_id", "provider_key", name="provider_owner_key_unique"),
        sa.UniqueConstraint("id", "owner_id", name="provider_id_owner_unique"),
        sa.CheckConstraint(
            "kind IN ('llm', 'stt', 'tts', 'embedding', 'vision')",
            name="provider_kind_check",
        ),
        sa.CheckConstraint(
            "adapter_type IN ('openai_compatible', 'typecast')",
            name="provider_adapter_type_check",
        ),
        sa.CheckConstraint(
            "max_concurrent_requests = 1", name="provider_max_concurrent_requests_check"
        ),
        sa.CheckConstraint(
            "capability ? 'schema_version' AND capability->>'schema_version' = '1'",
            name="provider_capability_check",
        ),
        sa.CheckConstraint(
            "cardinality(capabilities) >= 1 AND capabilities <@ ARRAY['llm', 'stt', 'tts', 'embedding', 'vision']::text[]",
            name="provider_capabilities_check",
        ),
        sa.CheckConstraint(
            "capability_models ? 'schema_version' AND capability_models->>'schema_version' = '1' "
            "AND jsonb_typeof(capability_models->'models') = 'object'",
            name="provider_capability_models_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(capability_speech_options) = 'object' "
            "AND capability_speech_options ? 'schema_version' "
            "AND capability_speech_options->>'schema_version' = '1'",
            name="provider_capability_speech_options_check",
        ),
        sa.CheckConstraint("timeout_seconds > 0", name="provider_timeout_seconds_check"),
        sa.CheckConstraint("fallback_order >= 0", name="provider_fallback_order_check"),
        sa.CheckConstraint("policy_version > 0", name="provider_policy_version_check"),
    )
    op.create_index(
        "provider_llm_key_scope_unique",
        "provider",
        ["owner_id", "key_scope_hash"],
        unique=True,
        postgresql_where=sa.text("'llm' = ANY(capabilities) AND key_scope_hash IS NOT NULL"),
    )
    op.create_index(
        "provider_default_llm_unique",
        "provider",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("'llm' = ANY(capabilities) AND is_default"),
    )
    op.create_table(
        "usage_policy",
        sa.Column(
            "provider_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("provider.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("metric", sa.Text, nullable=False),
        sa.Column("window_unit", sa.Text, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("threshold", sa.Float, nullable=True),
        sa.Column("cost_per_1k_input_tokens", sa.Float, nullable=True),
        sa.Column("cost_per_1k_output_tokens", sa.Float, nullable=True),
        sa.Column("currency", sa.Text, nullable=False, server_default=sa.text("'USD'")),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.CheckConstraint(
            "metric IN ('requests', 'tokens', 'cost')", name="usage_policy_metric_check"
        ),
        sa.CheckConstraint(
            "window_unit IN ('day', 'month')", name="usage_policy_window_unit_check"
        ),
        sa.CheckConstraint(
            "mode IN ('unlimited', 'soft', 'hard')", name="usage_policy_mode_check"
        ),
        sa.CheckConstraint(
            "threshold IS NULL OR threshold >= 0", name="usage_policy_threshold_check"
        ),
        sa.CheckConstraint(
            "cost_per_1k_input_tokens IS NULL OR cost_per_1k_input_tokens >= 0",
            name="usage_policy_cost_per_1k_input_tokens_check",
        ),
        sa.CheckConstraint(
            "cost_per_1k_output_tokens IS NULL OR cost_per_1k_output_tokens >= 0",
            name="usage_policy_cost_per_1k_output_tokens_check",
        ),
        sa.CheckConstraint("version > 0", name="usage_policy_version_check"),
        sa.CheckConstraint(
            "(mode = 'unlimited') = (threshold IS NULL)", name="usage_policy_check"
        ),
    )
    op.create_table(
        "usage_ledger",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "provider_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("provider.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_key", sa.Text, nullable=False),
        sa.Column("request_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column("prompt_tokens", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("completion_tokens", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("total_tokens", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("measured", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("latency_ms", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("ttft_ms", sa.Integer, nullable=True),
        sa.Column("estimated_cost", sa.Float, nullable=True),
        sa.Column("currency", sa.Text, nullable=False, server_default=sa.text("'USD'")),
        sa.Column(
            "soft_limit_warning", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("prompt_tokens >= 0", name="usage_ledger_prompt_tokens_check"),
        sa.CheckConstraint(
            "completion_tokens >= 0", name="usage_ledger_completion_tokens_check"
        ),
        sa.CheckConstraint("total_tokens >= 0", name="usage_ledger_total_tokens_check"),
        sa.CheckConstraint("latency_ms >= 0", name="usage_ledger_latency_ms_check"),
    )
    op.create_index(
        "usage_ledger_provider_time",
        "usage_ledger",
        ["owner_id", "provider_id", sa.text("occurred_at DESC")],
    )
    op.create_table(
        "gateway_request",
        sa.Column("request_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "provider_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("provider.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key_scope_hash", sa.Text, nullable=False),
        sa.Column("lifecycle_state", sa.Text, nullable=False),
        sa.Column("remote_id", sa.Text, nullable=True),
        sa.Column("owner_epoch", sa.BigInteger, nullable=False),
        sa.Column("unknown_status", sa.Text, nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "lifecycle_state IN ('active', 'completed', 'cancelled', 'failed', 'unknown')",
            name="gateway_request_lifecycle_state_check",
        ),
        sa.CheckConstraint("owner_epoch >= 0", name="gateway_request_owner_epoch_check"),
    )
    op.create_index(
        "gateway_request_provider_state",
        "gateway_request",
        ["owner_id", "provider_id", sa.text("started_at DESC")],
    )
    op.create_table(
        "provider_audit",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "provider_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("provider.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("record", postgresql.JSONB, nullable=False),
        sa.CheckConstraint(
            "record ? 'schema_version' AND record->>'schema_version' = '1'",
            name="provider_audit_record_check",
        ),
    )
    op.create_index(
        "provider_audit_owner_time",
        "provider_audit",
        ["owner_id", sa.text("occurred_at DESC")],
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON provider_audit FROM PUBLIC")


def downgrade() -> None:
    op.drop_table("provider_audit")
    op.drop_table("gateway_request")
    op.drop_table("usage_ledger")
    op.drop_table("usage_policy")
    op.drop_table("provider")
    op.drop_table("secret_ref")
