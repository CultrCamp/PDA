"""SQLAlchemy metadata for the PostgreSQL schema (ADR-023).

Every table, constraint, index, view, partition and pgvector type is declared
here. Alembic migrations and repository queries share this single source.
"""

from __future__ import annotations

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    Sequence,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    JSONB,
    TSVECTOR,
    UUID,
)
from sqlalchemy.dialects.postgresql import BYTEA as _BYTEA

metadata = MetaData()

# ---------------------------------------------------------------------------
# Custom types
# ---------------------------------------------------------------------------


def _uuid() -> UUID:
    return UUID(as_uuid=True)


def _text_array() -> ARRAY:
    return ARRAY(Text)


def _uuid_array() -> ARRAY:
    return ARRAY(UUID(as_uuid=True))


# ---------------------------------------------------------------------------
# 0001_base
# ---------------------------------------------------------------------------

owner = Table(
    "owner",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("singleton", Boolean, nullable=False, server_default=text("true")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("display_name", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=True),
    Column(
        "event_sequence",
        BigInteger,
        nullable=False,
        server_default=text("0"),
    ),
    UniqueConstraint("singleton", name="owner_singleton_key"),
    CheckConstraint("singleton", name="owner_singleton_check"),
    CheckConstraint("event_sequence >= 0", name="owner_event_sequence_check"),
)

# ---------------------------------------------------------------------------
# 0002_providers
# ---------------------------------------------------------------------------

secret_ref = Table(
    "secret_ref",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("logical_ref", Text, nullable=False),
    Column("key_version", Integer, nullable=False),
    Column("secret_cipher", _BYTEA, nullable=False),
    Column(
        "rotated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "owner_id", "logical_ref", name="secret_ref_owner_id_logical_ref_key"
    ),
    CheckConstraint("key_version > 0", name="secret_ref_key_version_check"),
)

provider = Table(
    "provider",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("provider_key", Text, nullable=False),
    Column("adapter_type", Text, nullable=False),
    Column("endpoint", Text, nullable=False),
    Column("model_or_voice", Text, nullable=True),
    Column(
        "secret_ref_id",
        _uuid(),
        ForeignKey("secret_ref.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("key_scope_hash", Text, nullable=True),
    Column(
        "max_concurrent_requests", Integer, nullable=False, server_default=text("1")
    ),
    Column(
        "capability",
        JSONB,
        nullable=False,
        server_default=literal_column("""'{"schema_version": 1}'::jsonb"""),
    ),
    Column(
        "capabilities",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY['llm']::text[]"),
    ),
    Column(
        "capability_models",
        JSONB,
        nullable=False,
        server_default=literal_column(
            """'{"schema_version": 1, "models": {}}'::jsonb"""
        ),
    ),
    Column(
        "capability_speech_options",
        JSONB,
        nullable=False,
        server_default=literal_column(
            """'{"schema_version":1,"stt":null,"tts":null}'::jsonb"""
        ),
    ),
    Column("timeout_seconds", Double, nullable=False, server_default=text("60.0")),
    Column("is_default", Boolean, nullable=False, server_default=text("false")),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column("allow_fallback", Boolean, nullable=False, server_default=text("false")),
    Column("fallback_order", Integer, nullable=False, server_default=text("0")),
    Column("policy_version", Integer, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint("owner_id", "provider_key", name="provider_owner_key_unique"),
    UniqueConstraint("id", "owner_id", name="provider_id_owner_unique"),
    CheckConstraint(
        "kind IN ('llm', 'stt', 'tts', 'embedding', 'vision', 'decision')",
        name="provider_kind_check",
    ),
    CheckConstraint(
        "adapter_type IN ('openai_compatible', 'typecast', "
        "'rest_decisions_v1', 'typesafe_systemone_v1')",
        name="provider_adapter_type_check",
    ),
    CheckConstraint(
        "max_concurrent_requests = 1", name="provider_max_concurrent_requests_check"
    ),
    CheckConstraint(
        "capability ? 'schema_version' AND capability->>'schema_version' = '1'",
        name="provider_capability_check",
    ),
    CheckConstraint(
        "cardinality(capabilities) >= 1 AND capabilities <@ "
        "ARRAY['llm', 'stt', 'tts', 'embedding', 'vision', 'decision']::text[]",
        name="provider_capabilities_check",
    ),
    CheckConstraint(
        "capability_models ? 'schema_version' AND capability_models->>'schema_version' = '1' "
        "AND jsonb_typeof(capability_models->'models') = 'object'",
        name="provider_capability_models_check",
    ),
    CheckConstraint(
        "jsonb_typeof(capability_speech_options) = 'object' "
        "AND capability_speech_options ? 'schema_version' "
        "AND capability_speech_options->>'schema_version' = '1'",
        name="provider_capability_speech_options_check",
    ),
    CheckConstraint("timeout_seconds > 0", name="provider_timeout_seconds_check"),
    CheckConstraint("fallback_order >= 0", name="provider_fallback_order_check"),
    CheckConstraint("policy_version > 0", name="provider_policy_version_check"),
)

Index(
    "provider_llm_key_scope_unique",
    provider.c.owner_id,
    provider.c.key_scope_hash,
    unique=True,
    postgresql_where=text("'llm' = ANY(capabilities) AND key_scope_hash IS NOT NULL"),
)
Index(
    "provider_default_llm_unique",
    provider.c.owner_id,
    unique=True,
    postgresql_where=text("'llm' = ANY(capabilities) AND is_default"),
)

usage_policy = Table(
    "usage_policy",
    metadata,
    Column(
        "provider_id",
        _uuid(),
        ForeignKey("provider.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("metric", Text, nullable=False),
    Column("window_unit", Text, nullable=False),
    Column("mode", Text, nullable=False),
    Column("threshold", Double, nullable=True),
    Column("cost_per_1k_input_tokens", Double, nullable=True),
    Column("cost_per_1k_output_tokens", Double, nullable=True),
    Column("currency", Text, nullable=False, server_default=text("'USD'")),
    Column("version", Integer, nullable=False, server_default=text("1")),
    CheckConstraint(
        "metric IN ('requests', 'tokens', 'cost', 'audio_seconds')",
        name="usage_policy_metric_check",
    ),
    CheckConstraint(
        "window_unit IN ('day', 'month')", name="usage_policy_window_unit_check"
    ),
    CheckConstraint(
        "mode IN ('unlimited', 'soft', 'hard')", name="usage_policy_mode_check"
    ),
    CheckConstraint(
        "threshold IS NULL OR threshold >= 0", name="usage_policy_threshold_check"
    ),
    CheckConstraint(
        "cost_per_1k_input_tokens IS NULL OR cost_per_1k_input_tokens >= 0",
        name="usage_policy_cost_per_1k_input_tokens_check",
    ),
    CheckConstraint(
        "cost_per_1k_output_tokens IS NULL OR cost_per_1k_output_tokens >= 0",
        name="usage_policy_cost_per_1k_output_tokens_check",
    ),
    CheckConstraint("version > 0", name="usage_policy_version_check"),
    CheckConstraint(
        "(mode = 'unlimited') = (threshold IS NULL)",
        name="usage_policy_check",
    ),
)

usage_ledger = Table(
    "usage_ledger",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "provider_id",
        _uuid(),
        ForeignKey("provider.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("provider_key", Text, nullable=False),
    Column("request_id", _uuid(), nullable=False),
    Column("model", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("error_code", Text, nullable=True),
    Column("prompt_tokens", Integer, nullable=False, server_default=text("0")),
    Column("completion_tokens", Integer, nullable=False, server_default=text("0")),
    Column("total_tokens", Integer, nullable=False, server_default=text("0")),
    Column("measured", Boolean, nullable=False, server_default=text("true")),
    Column("latency_ms", Integer, nullable=False, server_default=text("0")),
    Column("ttft_ms", Integer, nullable=True),
    Column("estimated_cost", Double, nullable=True),
    Column("currency", Text, nullable=False, server_default=text("'USD'")),
    Column("soft_limit_warning", Boolean, nullable=False, server_default=text("false")),
    Column("pricing_version", Integer, nullable=True),
    Column("unit", Text, nullable=False, server_default=text("'tokens'")),
    Column("audio_seconds", Double, nullable=True),
    Column("period_utc", Date, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint("prompt_tokens >= 0", name="usage_ledger_prompt_tokens_check"),
    CheckConstraint(
        "completion_tokens >= 0", name="usage_ledger_completion_tokens_check"
    ),
    CheckConstraint("total_tokens >= 0", name="usage_ledger_total_tokens_check"),
    CheckConstraint("latency_ms >= 0", name="usage_ledger_latency_ms_check"),
    CheckConstraint(
        "unit IN ('tokens', 'audio_seconds')", name="usage_ledger_unit_check"
    ),
    CheckConstraint(
        "audio_seconds IS NULL OR audio_seconds >= 0",
        name="usage_ledger_audio_seconds_check",
    ),
)

Index(
    "usage_ledger_provider_time",
    usage_ledger.c.owner_id,
    usage_ledger.c.provider_id,
    usage_ledger.c.occurred_at.desc(),
)

gateway_request = Table(
    "gateway_request",
    metadata,
    Column("request_id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "provider_id",
        _uuid(),
        ForeignKey("provider.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("key_scope_hash", Text, nullable=False),
    Column("lifecycle_state", Text, nullable=False),
    Column("remote_id", Text, nullable=True),
    Column("owner_epoch", BigInteger, nullable=False),
    Column("unknown_status", Text, nullable=True),
    Column(
        "started_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "lifecycle_state IN ('active', 'completed', 'cancelled', 'failed', 'unknown')",
        name="gateway_request_lifecycle_state_check",
    ),
    CheckConstraint("owner_epoch >= 0", name="gateway_request_owner_epoch_check"),
)

Index(
    "gateway_request_provider_state",
    gateway_request.c.owner_id,
    gateway_request.c.provider_id,
    gateway_request.c.started_at.desc(),
)

provider_audit = Table(
    "provider_audit",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "provider_id",
        _uuid(),
        ForeignKey("provider.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("action", Text, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("record", JSONB, nullable=False),
    CheckConstraint(
        "record ? 'schema_version' AND record->>'schema_version' = '1'",
        name="provider_audit_record_check",
    ),
)

Index(
    "provider_audit_owner_time",
    provider_audit.c.owner_id,
    provider_audit.c.occurred_at.desc(),
)

# ---------------------------------------------------------------------------
# 0003_characters
# ---------------------------------------------------------------------------

persona = Table(
    "persona",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("name", Text, nullable=False),
    Column("core_version", Integer, nullable=False),
    UniqueConstraint("id", "owner_id", name="persona_id_owner_id_key"),
    CheckConstraint("core_version > 0", name="persona_core_version_check"),
)

persona_traits = Table(
    "persona_traits",
    metadata,
    Column("persona_id", _uuid(), ForeignKey("persona.id"), primary_key=True),
    Column("tone", Text, nullable=False),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("base_system_prompt_cipher", _BYTEA, nullable=True),
    Column("base_system_prompt_key_version", Integer, nullable=True),
    CheckConstraint("version > 0", name="persona_traits_version_check"),
    CheckConstraint(
        "(base_system_prompt_cipher IS NULL AND base_system_prompt_key_version IS NULL) "
        "OR (base_system_prompt_cipher IS NOT NULL AND base_system_prompt_key_version IS NOT NULL "
        "AND base_system_prompt_key_version > 0)",
        name="persona_base_prompt_envelope",
    ),
)

character_bundle = Table(
    "character_bundle",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("persona_id", _uuid(), nullable=False, unique=True),
    Column("name", Text, nullable=False),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("model_id", Text, nullable=False),
    Column("rig_path", Text, nullable=False),
    Column("provider_id", _uuid(), nullable=True),
    Column("voice", Text, nullable=True),
    Column("voice_style", Text, nullable=True),
    UniqueConstraint("id", "persona_id", name="character_bundle_id_persona_id_key"),
    UniqueConstraint("id", "owner_id", name="character_bundle_id_owner_unique"),
    ForeignKeyConstraint(
        ["persona_id", "owner_id"],
        ["persona.id", "persona.owner_id"],
        name="character_bundle_persona_id_owner_id_fkey",
    ),
    ForeignKeyConstraint(
        ["provider_id", "owner_id"],
        ["provider.id", "provider.owner_id"],
        name="character_bundle_provider_id_owner_id_fkey",
    ),
    CheckConstraint(
        "length(name) BETWEEN 1 AND 128", name="character_bundle_name_check"
    ),
    CheckConstraint("version > 0", name="character_bundle_version_check"),
    CheckConstraint(
        "model_id ~ '^[a-z0-9][a-z0-9-]{0,63}$'",
        name="character_bundle_model_id_check",
    ),
    CheckConstraint(
        "rig_path ~ '^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\\.json$'",
        name="character_bundle_rig_path_check",
    ),
    CheckConstraint(
        "voice IS NULL OR length(voice) BETWEEN 1 AND 200",
        name="character_bundle_voice_check",
    ),
    CheckConstraint(
        "voice_style IS NULL OR length(voice_style) BETWEEN 1 AND 200",
        name="character_bundle_voice_style_check",
    ),
    CheckConstraint(
        "(voice IS NULL AND voice_style IS NULL) OR provider_id IS NOT NULL",
        name="character_bundle_voice_source_check",
    ),
    CheckConstraint(
        "voice IS NULL OR provider_id IS NOT NULL",
        name="character_bundle_check",
    ),
)

character_registration = Table(
    "character_registration",
    metadata,
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("idempotency_key", _uuid(), nullable=False),
    Column(
        "character_id",
        _uuid(),
        ForeignKey("character_bundle.id"),
        nullable=False,
    ),
    Column("request_hash", _BYTEA, nullable=False),
    PrimaryKeyConstraint("owner_id", "idempotency_key"),
)

# ---------------------------------------------------------------------------
# 0004_chat + 0011_chat_voice + 0016_retention_ephemeral
# ---------------------------------------------------------------------------

conversation = Table(
    "conversation",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("persona_id", _uuid(), nullable=False),
    Column("character_id", _uuid(), nullable=True),
    Column("active", Boolean, nullable=False, server_default=text("true")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column("message_sequence", BigInteger, nullable=False, server_default=text("0")),
    Column("event_sequence", BigInteger, nullable=False, server_default=text("0")),
    Column("status", Text, nullable=False, server_default=text("'open'")),
    Column("archived_at", DateTime(timezone=True), nullable=True),
    Column(
        "retention_policy_id",
        _uuid(),
        ForeignKey("retention_policy.id"),
        nullable=True,
    ),
    ForeignKeyConstraint(
        ["persona_id", "owner_id"],
        ["persona.id", "persona.owner_id"],
        name="conversation_persona_id_owner_id_fkey",
    ),
    ForeignKeyConstraint(
        ["character_id", "persona_id"],
        ["character_bundle.id", "character_bundle.persona_id"],
        name="conversation_character_id_persona_id_fkey",
    ),
    CheckConstraint("status IN ('open', 'archived')", name="conversation_status_check"),
)

Index(
    "conversation_active_singleton",
    text("(true)"),
    unique=True,
    postgresql_where=text("active"),
)

chat_job = Table(
    "chat_job",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "conversation_id",
        _uuid(),
        ForeignKey("conversation.id"),
        nullable=False,
    ),
    Column("input_sequence", BigInteger, nullable=False),
    Column("idempotency_key", _uuid(), nullable=False),
    Column("trace_id", _uuid(), nullable=False),
    Column("state", Text, nullable=False),
    Column("checkpoint", Text, nullable=False, server_default=text("'admitted'")),
    Column("cancel_requested", Boolean, nullable=False, server_default=text("false")),
    Column("lease_owner", _uuid(), nullable=True),
    Column("lease_until", DateTime(timezone=True), nullable=True),
    Column("error_code", Text, nullable=True),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "conversation_id",
        "idempotency_key",
        name="chat_job_conversation_id_idempotency_key_key",
    ),
    UniqueConstraint("id", "conversation_id", name="chat_job_id_conversation_id_key"),
    CheckConstraint(
        "state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
        name="chat_job_state_check",
    ),
    CheckConstraint(
        "checkpoint IN ('admitted', 'provider_started', 'terminal')",
        name="chat_job_checkpoint_check",
    ),
    CheckConstraint(
        "(state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
        name="chat_job_check",
    ),
)

Index(
    "chat_job_pending",
    chat_job.c.conversation_id,
    chat_job.c.input_sequence,
    postgresql_where=text("state IN ('queued', 'running')"),
)
Index(
    "chat_job_single_running",
    text("(true)"),
    unique=True,
    postgresql_where=text("state = 'running'"),
)

chat_attempt = Table(
    "chat_attempt",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("job_id", _uuid(), ForeignKey("chat_job.id"), nullable=False, unique=True),
    Column("worker_id", _uuid(), nullable=False),
    Column(
        "started_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    Column("error_code", Text, nullable=True),
)

message = Table(
    "message",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("conversation_id", _uuid(), nullable=False),
    Column("turn_id", _uuid(), nullable=False),
    Column("sequence", BigInteger, nullable=False),
    Column("role", Text, nullable=False),
    Column("content_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("expired_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint(
        "conversation_id", "sequence", name="message_conversation_id_sequence_key"
    ),
    UniqueConstraint("turn_id", "role", name="message_turn_id_role_key"),
    ForeignKeyConstraint(
        ["turn_id", "conversation_id"],
        ["chat_job.id", "chat_job.conversation_id"],
        name="message_turn_id_conversation_id_fkey",
    ),
    CheckConstraint("role IN ('user', 'assistant')", name="message_role_check"),
    CheckConstraint(
        "(content_cipher IS NULL) = (expired_at IS NOT NULL) "
        "AND (key_version IS NULL) = (expired_at IS NOT NULL)",
        name="message_expiry_pair",
    ),
)

Index(
    "message_expires_at",
    message.c.expires_at,
    postgresql_where=text("expired_at IS NULL"),
)

message_part = Table(
    "message_part",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "message_id",
        _uuid(),
        ForeignKey("message.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("position", Integer, nullable=False),
    Column("part_type", Text, nullable=False),
    Column("text_or_ref_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column("rendered_html_cipher", _BYTEA, nullable=True),
    Column("source_spec_cipher", _BYTEA, nullable=True),
    Column("data_cipher", _BYTEA, nullable=True),
    Column("widget_version", Integer, nullable=True),
    Column(
        "fetched_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("render_status", Text, nullable=True),
    UniqueConstraint(
        "message_id", "position", name="message_part_message_id_position_key"
    ),
    CheckConstraint("part_type IN ('text', 'widget')", name="message_part_type_check"),
    CheckConstraint("position >= 0", name="message_part_position_check"),
    CheckConstraint(
        "(part_type = 'widget') = (render_status IS NOT NULL)",
        name="message_part_render_status_check",
    ),
)

widget_instance = Table(
    "widget_instance",
    metadata,
    Column(
        "message_part_id",
        _uuid(),
        ForeignKey("message_part.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("widget_id", Text, nullable=True),
    Column("template_hash", Text, nullable=False),
    Column("render_mode", Text, nullable=False),
    Column("sanitized_html_cipher", _BYTEA, nullable=False),
    Column("source_cipher", _BYTEA, nullable=True),
    Column("data_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint(
        "render_mode IN ('template', 'guideline', 'generated')",
        name="widget_instance_render_mode_check",
    ),
)

chat_outbox = Table(
    "chat_outbox",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column("conversation_id", _uuid(), nullable=False),
    Column("stream_id", _uuid(), nullable=False),
    Column("seq", BigInteger, nullable=False),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    Column("type", Text, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("trace_id", _uuid(), nullable=False),
    Column("content_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column("error_code", Text, nullable=True),
    UniqueConstraint(
        "conversation_id", "seq", name="chat_outbox_conversation_id_seq_key"
    ),
    ForeignKeyConstraint(
        ["stream_id", "conversation_id"],
        ["chat_job.id", "chat_job.conversation_id"],
        name="chat_outbox_stream_id_conversation_id_fkey",
    ),
    CheckConstraint("schema_version = 1", name="chat_outbox_schema_version_check"),
    CheckConstraint(
        "type IN ('chat.queued', 'chat.started', 'chat.delta', 'chat.voice', "
        "'chat.part', 'chat.completed', 'chat.failed', 'chat.cancelled')",
        name="chat_outbox_type_check",
    ),
    CheckConstraint(
        "(type IN ('chat.delta', 'chat.voice', 'chat.part')) = "
        "(content_cipher IS NOT NULL)",
        name="chat_outbox_content_check",
    ),
    CheckConstraint(
        "(content_cipher IS NULL) = (key_version IS NULL)",
        name="chat_outbox_key_check",
    ),
    CheckConstraint(
        "(type = 'chat.failed') = (error_code IS NOT NULL) OR "
        "(type = 'chat.cancelled' AND error_code IS NOT NULL)",
        name="chat_outbox_error_check",
    ),
)

Index(
    "chat_outbox_stream_seq",
    chat_outbox.c.stream_id,
    chat_outbox.c.seq,
)

# ---------------------------------------------------------------------------
# 0036_chat_submission_receipt
# ---------------------------------------------------------------------------

chat_submission = Table(
    "chat_submission",
    metadata,
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("idempotency_key", _uuid(), nullable=False),
    Column("conversation_id", _uuid(), nullable=True),
    Column("turn_id", _uuid(), nullable=True),
    Column("request_hash", LargeBinary(32), nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    PrimaryKeyConstraint("owner_id", "idempotency_key"),
)

# ---------------------------------------------------------------------------
# 0027_chat_attachments
# ---------------------------------------------------------------------------

attachment_blob = Table(
    "attachment_blob",
    metadata,
    Column("ref", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("content_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=False),
    Column("storage_adapter", Text, nullable=True),
    Column("storage_key", Text, nullable=True),
    Column("storage_fingerprint", Text, nullable=True),
    Column(
        "storage_state",
        Text,
        nullable=False,
        server_default=text("'stored'"),
    ),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint(
        "(storage_adapter IS NULL) = (storage_key IS NULL) "
        "AND (storage_adapter IS NULL) = (storage_fingerprint IS NULL)",
        name="attachment_blob_storage_pair",
    ),
    CheckConstraint(
        "content_cipher IS NOT NULL OR storage_adapter IS NOT NULL",
        name="attachment_blob_storage_source",
    ),
    CheckConstraint(
        "storage_state IN ('pending', 'stored', 'pending_delete')",
        name="attachment_blob_storage_state_check",
    ),
    CheckConstraint(
        "storage_state = 'stored' OR "
        "(storage_adapter IS NOT NULL AND storage_key IS NOT NULL)",
        name="attachment_blob_storage_required",
    ),
)

message_attachment = Table(
    "message_attachment",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "conversation_id",
        _uuid(),
        ForeignKey("conversation.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "message_id",
        _uuid(),
        ForeignKey("message.id", ondelete="CASCADE"),
        nullable=True,
    ),
    Column(
        "ref",
        _uuid(),
        ForeignKey("attachment_blob.ref", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("filename_cipher", _BYTEA, nullable=True),
    Column("filename_key_version", Integer, nullable=True),
    Column("kind", Text, nullable=False),
    Column("mime", Text, nullable=False),
    Column("size", BigInteger, nullable=False),
    Column("content_hash", Text, nullable=False),
    Column("consent", Boolean, nullable=False),
    Column("persistence", Boolean, nullable=False, server_default=text("true")),
    Column("status", Text, nullable=False, server_default=text("'uploaded'")),
    Column("derived_cipher", _BYTEA, nullable=True),
    Column("derived_key_version", Integer, nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("ref", name="message_attachment_ref_key"),
    CheckConstraint(
        "kind IN ('image', 'pdf', 'text', 'office')",
        name="message_attachment_kind_check",
    ),
    CheckConstraint(
        "status IN ('uploaded', 'attached', 'expired', 'deleted')",
        name="message_attachment_status_check",
    ),
    CheckConstraint("size >= 0", name="message_attachment_size_check"),
    CheckConstraint("consent", name="message_attachment_consent_check"),
    CheckConstraint(
        "(filename_cipher IS NULL) = (filename_key_version IS NULL)",
        name="message_attachment_filename_pair",
    ),
    CheckConstraint(
        "(derived_cipher IS NULL) = (derived_key_version IS NULL)",
        name="message_attachment_derived_pair",
    ),
    CheckConstraint(
        "(status IN ('expired', 'deleted')) = (deleted_at IS NOT NULL)",
        name="message_attachment_deleted_state",
    ),
    CheckConstraint(
        "(status IN ('expired', 'deleted')) = (ref IS NULL)",
        name="message_attachment_ref_state",
    ),
    CheckConstraint(
        "status <> 'attached' OR message_id IS NOT NULL",
        name="message_attachment_attached_message_check",
    ),
    CheckConstraint(
        "status <> 'uploaded' OR message_id IS NULL",
        name="message_attachment_uploaded_message_check",
    ),
)

Index("message_attachment_message", message_attachment.c.message_id)
Index("message_attachment_conversation", message_attachment.c.conversation_id)
Index(
    "message_attachment_pending",
    message_attachment.c.owner_id,
    message_attachment.c.expires_at,
    postgresql_where=text("message_id IS NULL AND status = 'uploaded'"),
)

# ---------------------------------------------------------------------------
# 0005_worker_heartbeat
# ---------------------------------------------------------------------------

worker_heartbeat = Table(
    "worker_heartbeat",
    metadata,
    Column("role", Text, primary_key=True),
    Column("instance_id", _uuid(), nullable=False),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("status", Text, nullable=False),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    CheckConstraint("role IN ('agent', 'notify')", name="worker_heartbeat_role_check"),
    CheckConstraint(
        "status IN ('ready', 'blocked')", name="worker_heartbeat_status_check"
    ),
    CheckConstraint("schema_version = 1", name="worker_heartbeat_schema_version_check"),
)

# ---------------------------------------------------------------------------
# 0006_auth
# ---------------------------------------------------------------------------

auth_audit = Table(
    "auth_audit",
    metadata,
    Column(
        "id",
        BigInteger,
        Identity(always=True),
        primary_key=True,
    ),
    Column("event", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("trace_id", _uuid(), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("actor_id", _uuid(), nullable=True),
    Column("session_id", _uuid(), nullable=True),
    Column("target_id", String(128), nullable=True),
    Column("status_code", Integer, nullable=True),
    Column("error_code", String(64), nullable=True),
    Column("device_id", _uuid(), nullable=True),
    Column("credential_id", Text, nullable=True),
    Column("key_id", Text, nullable=True),
    Column("assurance_level", SmallInteger, nullable=True),
    Column("reason", Text, nullable=True),
    CheckConstraint("outcome IN ('ok','denied')", name="auth_audit_outcome_check"),
    CheckConstraint(
        "status_code BETWEEN 100 AND 599", name="auth_audit_status_code_check"
    ),
    CheckConstraint(
        "assurance_level IS NULL OR assurance_level BETWEEN 0 AND 2",
        name="auth_audit_assurance_level_check",
    ),
)

# ---------------------------------------------------------------------------
# 0044_normalized_auth_schema
# ---------------------------------------------------------------------------

passkey_credential = Table(
    "passkey_credential",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("credential_id", Text, nullable=False),
    Column("public_key", _BYTEA, nullable=False),
    Column("aaguid", _uuid(), nullable=True),
    Column(
        "transports",
        _text_array(),
        nullable=False,
        server_default=text("'{}'::text[]"),
    ),
    Column("sign_count", BigInteger, nullable=False, server_default=text("0")),
    Column("flags", Integer, nullable=False, server_default=text("0")),
    Column("backup_eligible", Boolean, nullable=True),
    Column("backup_state", Boolean, nullable=True),
    Column("label", Text, nullable=False, server_default=text("'Passkey'")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("revoked_reason", Text, nullable=True),
    UniqueConstraint("credential_id", name="passkey_credential_credential_id_key"),
    CheckConstraint("sign_count >= 0", name="passkey_credential_sign_count_check"),
    CheckConstraint(
        "length(label) BETWEEN 1 AND 80", name="passkey_credential_label_check"
    ),
    CheckConstraint(
        "revoked_reason IS NULL OR revoked_at IS NOT NULL",
        name="passkey_credential_revoked_reason_check",
    ),
)

Index("passkey_credential_owner", passkey_credential.c.owner_id)
Index(
    "passkey_credential_owner_active",
    passkey_credential.c.owner_id,
    postgresql_where=text("revoked_at IS NULL"),
)

device = Table(
    "device",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("name", Text, nullable=False),
    Column("client_type", Text, nullable=False),
    Column("assurance_level", SmallInteger, nullable=False, server_default=text("0")),
    Column("trust_state", Text, nullable=False, server_default=text("'pending'")),
    Column("trust_established_at", DateTime(timezone=True), nullable=True),
    Column("trust_expires_at", DateTime(timezone=True), nullable=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("last_seen_at", DateTime(timezone=True), nullable=True),
    Column("last_proof_at", DateTime(timezone=True), nullable=True),
    Column(
        "capabilities",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    ),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("revoked_reason", Text, nullable=True),
    Column("version", Integer, nullable=False, server_default=text("1")),
    CheckConstraint("length(name) BETWEEN 1 AND 120", name="device_name_check"),
    CheckConstraint(
        "assurance_level BETWEEN 0 AND 2", name="device_assurance_level_check"
    ),
    CheckConstraint(
        "trust_state IN ('pending', 'trusted', 'expired', 'revoked')",
        name="device_trust_state_check",
    ),
    CheckConstraint(
        "trust_established_at IS NULL OR trust_expires_at IS NULL "
        "OR trust_expires_at > trust_established_at",
        name="device_trust_expiry_check",
    ),
    CheckConstraint(
        "(trust_state = 'revoked') = (revoked_at IS NOT NULL)",
        name="device_revoked_state_check",
    ),
    CheckConstraint(
        "revoked_reason IS NULL OR revoked_at IS NOT NULL",
        name="device_revoked_reason_check",
    ),
    CheckConstraint("version >= 1", name="device_version_check"),
)

Index("device_owner", device.c.owner_id)
Index("device_owner_trust_state", device.c.owner_id, device.c.trust_state)

device_key = Table(
    "device_key",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "device_id",
        _uuid(),
        ForeignKey("device.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("key_id", Text, nullable=False),
    Column("public_key_jwk", JSONB, nullable=False),
    Column("algorithm", Text, nullable=False, server_default=text("'ES256'")),
    Column("protection", Text, nullable=False, server_default=text("'unknown'")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column(
        "rotated_from_key_id",
        _uuid(),
        ForeignKey("device_key.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("retired_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("revoked_reason", Text, nullable=True),
    UniqueConstraint("key_id", name="device_key_key_id_key"),
    CheckConstraint(
        "protection IN ('software_non_extractable', 'browser_managed', "
        "'hardware_backed', 'unknown')",
        name="device_key_protection_check",
    ),
    CheckConstraint(
        "rotated_from_key_id IS NULL OR rotated_from_key_id <> id",
        name="device_key_rotated_from_not_self_check",
    ),
    CheckConstraint(
        "revoked_reason IS NULL OR revoked_at IS NOT NULL",
        name="device_key_revoked_reason_check",
    ),
)

Index("device_key_device", device_key.c.device_id)
Index(
    "device_key_device_active",
    device_key.c.device_id,
    postgresql_where=text("revoked_at IS NULL AND retired_at IS NULL"),
)

auth_session = Table(
    "auth_session",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "device_id",
        _uuid(),
        ForeignKey("device.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column(
        "initial_credential_id",
        _uuid(),
        ForeignKey("passkey_credential.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("auth_method", Text, nullable=False),
    Column("binding_level", SmallInteger, nullable=False, server_default=text("0")),
    Column(
        "issued_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "last_activity_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("last_proof_at", DateTime(timezone=True), nullable=True),
    Column("last_verified_at", DateTime(timezone=True), nullable=True),
    Column("absolute_expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("revoked_reason", Text, nullable=True),
    Column("recovery", Boolean, nullable=False, server_default=text("false")),
    Column("version", Integer, nullable=False, server_default=text("1")),
    CheckConstraint(
        "auth_method IN ('passkey', 'oidc', 'device_renewal', 'recovery')",
        name="auth_session_auth_method_check",
    ),
    CheckConstraint(
        "binding_level BETWEEN 0 AND 2", name="auth_session_binding_level_check"
    ),
    CheckConstraint(
        "absolute_expires_at > issued_at",
        name="auth_session_absolute_expires_check",
    ),
    CheckConstraint(
        "revoked_reason IS NULL OR revoked_at IS NOT NULL",
        name="auth_session_revoked_reason_check",
    ),
    CheckConstraint(
        "binding_level = 0 OR device_id IS NOT NULL",
        name="auth_session_binding_device_check",
    ),
    CheckConstraint(
        "NOT recovery OR binding_level = 0",
        name="auth_session_recovery_binding_check",
    ),
    CheckConstraint("version >= 1", name="auth_session_version_check"),
)

Index(
    "auth_session_owner_issued",
    auth_session.c.owner_id,
    auth_session.c.issued_at.desc(),
)
Index(
    "auth_session_device",
    auth_session.c.device_id,
    postgresql_where=text("device_id IS NOT NULL"),
)
Index(
    "auth_session_initial_credential",
    auth_session.c.initial_credential_id,
    postgresql_where=text("initial_credential_id IS NOT NULL"),
)
Index(
    "auth_session_active_expiry",
    auth_session.c.absolute_expires_at,
    postgresql_where=text("revoked_at IS NULL"),
)

session_token = Table(
    "session_token",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "session_id",
        _uuid(),
        ForeignKey("auth_session.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("token_hash", Text, nullable=False),
    Column("csrf_hash", Text, nullable=False),
    Column(
        "issued_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("retired_at", DateTime(timezone=True), nullable=True),
    Column("grace_expires_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("token_hash", name="session_token_token_hash_key"),
    CheckConstraint(
        "(retired_at IS NULL) = (grace_expires_at IS NULL)",
        name="session_token_grace_pair_check",
    ),
    CheckConstraint(
        "grace_expires_at IS NULL OR grace_expires_at > retired_at",
        name="session_token_grace_expiry_check",
    ),
)

Index("session_token_session", session_token.c.session_id)
Index(
    "session_token_current_unique",
    session_token.c.session_id,
    unique=True,
    postgresql_where=text("retired_at IS NULL"),
)

auth_challenge = Table(
    "auth_challenge",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("purpose", Text, nullable=False),
    Column("challenge_hash", Text, nullable=False),
    Column(
        "state",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    ),
    Column("binding_type", Text, nullable=False),
    Column("binding_id", Text, nullable=False),
    Column(
        "session_id",
        _uuid(),
        ForeignKey("auth_session.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column(
        "device_id",
        _uuid(),
        ForeignKey("device.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("action_hash", Text, nullable=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("challenge_hash", name="auth_challenge_challenge_hash_key"),
    CheckConstraint(
        "purpose IN ('setup', 'login', 'register', 'reauth', 'device_register', "
        "'device_proof', 'device_key_rotate', 'recovery', 'connection_ticket')",
        name="auth_challenge_purpose_check",
    ),
    CheckConstraint("expires_at > created_at", name="auth_challenge_expires_check"),
)

Index("auth_challenge_expires_at", auth_challenge.c.expires_at)
Index(
    "auth_challenge_session",
    auth_challenge.c.session_id,
    postgresql_where=text("session_id IS NOT NULL"),
)
Index(
    "auth_challenge_device",
    auth_challenge.c.device_id,
    postgresql_where=text("device_id IS NOT NULL"),
)

recovery_code = Table(
    "recovery_code",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("generation", Integer, nullable=False, server_default=text("1")),
    Column("salt", Text, nullable=False),
    Column("digest", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("generation >= 1", name="recovery_code_generation_check"),
    CheckConstraint("expires_at > created_at", name="recovery_code_expires_check"),
    CheckConstraint(
        "used_at IS NULL OR revoked_at IS NULL",
        name="recovery_code_terminal_state_check",
    ),
)

Index(
    "recovery_code_owner_generation",
    recovery_code.c.owner_id,
    recovery_code.c.generation,
)
Index(
    "recovery_code_active",
    recovery_code.c.owner_id,
    recovery_code.c.expires_at,
    postgresql_where=text("used_at IS NULL AND revoked_at IS NULL"),
)

setup_token = Table(
    "setup_token",
    metadata,
    Column("token_hash", Text, primary_key=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
)

Index("setup_token_expires_at", setup_token.c.expires_at)

auth_attempt = Table(
    "auth_attempt",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("bucket_hash", Text, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)

Index(
    "auth_attempt_bucket_time", auth_attempt.c.bucket_hash, auth_attempt.c.occurred_at
)
Index("auth_attempt_occurred_at", auth_attempt.c.occurred_at)

# 0045_auth_proof_jti
auth_proof_jti = Table(
    "auth_proof_jti",
    metadata,
    Column("jti_hash", Text, primary_key=True),
    Column(
        "device_id",
        _uuid(),
        ForeignKey("device.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("expires_at > occurred_at", name="auth_proof_jti_expires_check"),
)

Index("auth_proof_jti_expires_at", auth_proof_jti.c.expires_at)

auth_revocation = Table(
    "auth_revocation",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", _uuid(), nullable=False),
    Column(
        "revoked_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("reason", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("trace_id", _uuid(), nullable=False),
    CheckConstraint(
        "entity_type IN ('passkey_credential', 'device', 'device_key', "
        "'auth_session', 'session_token', 'auth_challenge', 'recovery_code')",
        name="auth_revocation_entity_type_check",
    ),
    CheckConstraint("length(reason) > 0", name="auth_revocation_reason_check"),
    CheckConstraint("length(actor) > 0", name="auth_revocation_actor_check"),
)

Index(
    "auth_revocation_entity", auth_revocation.c.entity_type, auth_revocation.c.entity_id
)
Index("auth_revocation_revoked_at", auth_revocation.c.revoked_at)

auth_meta = Table(
    "auth_meta",
    metadata,
    Column("singleton", Boolean, primary_key=True, server_default=text("true")),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    Column(
        "revocation_high_water", BigInteger, nullable=False, server_default=text("0")
    ),
    Column("restore_guard_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("singleton", name="auth_meta_singleton_check"),
    CheckConstraint("schema_version >= 1", name="auth_meta_schema_version_check"),
    CheckConstraint(
        "revocation_high_water >= 0", name="auth_meta_revocation_high_water_check"
    ),
)

# ---------------------------------------------------------------------------
# 0007_tool_policy + 0015_tool_policy_immediate
# ---------------------------------------------------------------------------

tool_call = Table(
    "tool_call",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("idempotency_key", _uuid(), nullable=False),
    Column("state", JSONB, nullable=False),
    UniqueConstraint(
        "owner_id", "idempotency_key", name="tool_call_owner_id_idempotency_key_key"
    ),
    CheckConstraint(
        "state ? 'schema_version' AND state->>'schema_version' IN ('1', '2')",
        name="tool_call_schema_version_check",
    ),
    CheckConstraint("(state->>'id')::uuid = id", name="tool_call_check"),
    CheckConstraint(
        "(state#>>'{principal,owner_id}')::uuid = owner_id",
        name="tool_call_check1",
    ),
    CheckConstraint(
        "(state->>'idempotency_key')::uuid = idempotency_key",
        name="tool_call_check2",
    ),
)

tool_audit = Table(
    "tool_audit",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column("call_id", _uuid(), ForeignKey("tool_call.id"), nullable=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("event", Text, nullable=False),
    Column("record", JSONB, nullable=False),
    CheckConstraint(
        "record->>'schema_version' IN ('1', '2')",
        name="tool_audit_schema_version_check",
    ),
)

# ---------------------------------------------------------------------------
# 0008_emotion
# ---------------------------------------------------------------------------

emotion_state = Table(
    "emotion_state",
    metadata,
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("valence", Double, nullable=False, server_default=text("0")),
    Column("arousal", Double, nullable=False, server_default=text("0.35")),
    Column("dominance", Double, nullable=False, server_default=text("0.5")),
    Column("energy", Double, nullable=False, server_default=text("0.5")),
    Column("expression_hint", JSONB(none_as_null=True), nullable=True),
    Column(
        "last_event_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    CheckConstraint(
        "valence >= -1 AND valence <= 1", name="emotion_state_valence_check"
    ),
    CheckConstraint(
        "arousal >= 0 AND arousal <= 1", name="emotion_state_arousal_check"
    ),
    CheckConstraint(
        "dominance >= 0 AND dominance <= 1", name="emotion_state_dominance_check"
    ),
    CheckConstraint("energy >= 0 AND energy <= 1", name="emotion_state_energy_check"),
    CheckConstraint("version > 0", name="emotion_state_version_check"),
    CheckConstraint(
        "expression_hint IS NULL OR jsonb_typeof(expression_hint) = 'object'",
        name="emotion_state_expression_hint_check",
    ),
)

relationship_state = Table(
    "relationship_state",
    metadata,
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("affection", Double, nullable=False, server_default=text("0.4")),
    Column("familiarity", Double, nullable=False, server_default=text("0.25")),
    Column("window_started_at", DateTime(timezone=True), nullable=True),
    Column("window_affection_delta", Double, nullable=False, server_default=text("0")),
    Column(
        "window_familiarity_delta", Double, nullable=False, server_default=text("0")
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    CheckConstraint(
        "affection >= 0 AND affection <= 1", name="relationship_state_affection_check"
    ),
    CheckConstraint(
        "familiarity >= 0 AND familiarity <= 1",
        name="relationship_state_familiarity_check",
    ),
    CheckConstraint("version > 0", name="relationship_state_version_check"),
)

emotion_event = Table(
    "emotion_event",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("context_ref", _uuid(), nullable=True),
    Column("source", Text, nullable=False),
    Column("validated_delta", JSONB, nullable=False),
    Column("expression", JSONB(none_as_null=True), nullable=True),
    Column("reason", Text, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("owner_epoch", BigInteger, nullable=False),
    CheckConstraint(
        "source IN ('emotion_role', 'neutral_calibration')",
        name="emotion_event_source_check",
    ),
    CheckConstraint(
        "jsonb_typeof(validated_delta) = 'object'",
        name="emotion_event_validated_delta_check",
    ),
    CheckConstraint(
        "expression IS NULL OR jsonb_typeof(expression) = 'object'",
        name="emotion_event_expression_check",
    ),
    CheckConstraint("length(reason) <= 200", name="emotion_event_reason_check"),
    CheckConstraint("owner_epoch > 0", name="emotion_event_owner_epoch_check"),
)

Index(
    "emotion_event_persona_occurred",
    emotion_event.c.persona_id,
    emotion_event.c.occurred_at.desc(),
    emotion_event.c.event_id.desc(),
)

emotion_engine_owner = Table(
    "emotion_engine_owner",
    metadata,
    Column("singleton", Boolean, primary_key=True, server_default=text("true")),
    Column("instance_id", _uuid(), nullable=False),
    Column("owner_epoch", BigInteger, nullable=False),
    Column("lease_until", DateTime(timezone=True), nullable=False),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint("singleton", name="emotion_engine_owner_singleton_check"),
    CheckConstraint("owner_epoch > 0", name="emotion_engine_owner_owner_epoch_check"),
)

settings = Table(
    "settings",
    metadata,
    Column("scope", Text, nullable=False),
    Column("key", Text, nullable=False),
    Column("value", JSONB, nullable=False),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    PrimaryKeyConstraint("scope", "key"),
    CheckConstraint("schema_version = 1", name="settings_schema_version_check"),
    CheckConstraint("version > 0", name="settings_version_check"),
)

# ---------------------------------------------------------------------------
# 0013_memory
# ---------------------------------------------------------------------------

memory = Table(
    "memory",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("scope_kind", Text, nullable=False),
    Column(
        "character_id",
        _uuid(),
        ForeignKey("character_bundle.id"),
        nullable=True,
    ),
    Column("area", Text, nullable=False),
    Column("type", Text, nullable=False),
    Column("layer", Text, nullable=False),
    Column("content_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column("normalized_content_hash", Text, nullable=False),
    Column("fact_kind", Text, nullable=False),
    Column("confidence", Double, nullable=False),
    Column("importance", Double, nullable=False),
    Column("valid_from", DateTime(timezone=True), nullable=True),
    Column("valid_to", DateTime(timezone=True), nullable=True),
    Column("pinned", Boolean, nullable=False, server_default=text("false")),
    Column("status", Text, nullable=False),
    Column("current_revision_id", _uuid(), nullable=False),
    Column("last_accessed", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint(
        "scope_kind IN ('owner_shared', 'character')", name="memory_scope_kind_check"
    ),
    CheckConstraint(
        "area IN ('personal', 'knowledge', 'infrastructure', 'external', 'self')",
        name="memory_area_check",
    ),
    CheckConstraint(
        "type IN ('short_term', 'episodic', 'semantic', 'procedural', 'relational', 'self')",
        name="memory_type_check",
    ),
    CheckConstraint(
        "layer IN ('core', 'working', 'recent', 'long_term', 'archive')",
        name="memory_layer_check",
    ),
    CheckConstraint(
        "(content_cipher IS NULL) = (key_version IS NULL)",
        name="memory_content_envelope",
    ),
    CheckConstraint(
        "(status = 'deleted') = (content_cipher IS NULL)",
        name="memory_content_deleted_state",
    ),
    CheckConstraint(
        "key_version IS NULL OR key_version > 0", name="memory_key_version_check"
    ),
    CheckConstraint(
        "length(normalized_content_hash) = 64",
        name="memory_normalized_content_hash_check",
    ),
    CheckConstraint(
        "fact_kind IN ('explicit', 'inferred', 'verified_external')",
        name="memory_fact_kind_check",
    ),
    CheckConstraint(
        "confidence >= 0 AND confidence <= 1", name="memory_confidence_check"
    ),
    CheckConstraint(
        "importance >= 0 AND importance <= 1", name="memory_importance_check"
    ),
    CheckConstraint(
        "status IN ('active', 'pending_review', 'archived', 'merged', 'deleted')",
        name="memory_status_check",
    ),
    CheckConstraint("version > 0", name="memory_version_check"),
    CheckConstraint(
        "(scope_kind = 'owner_shared') = (character_id IS NULL)", name="memory_check"
    ),
    CheckConstraint(
        "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
        name="memory_check1",
    ),
    CheckConstraint(
        "scope_kind = 'character' OR type NOT IN ('episodic', 'relational', 'self')",
        name="memory_check2",
    ),
    CheckConstraint("scope_kind = 'character' OR area <> 'self'", name="memory_check3"),
)

Index(
    "memory_owner_scope_status",
    memory.c.owner_id,
    memory.c.scope_kind,
    memory.c.character_id,
    memory.c.area,
    memory.c.status,
)
Index(
    "memory_owner_updated",
    memory.c.owner_id,
    memory.c.updated_at.desc(),
    memory.c.id,
)
Index(
    "memory_owner_normalized",
    memory.c.owner_id,
    memory.c.normalized_content_hash,
)

memory_revision = Table(
    "memory_revision",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "memory_id",
        _uuid(),
        ForeignKey("memory.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("parent_id", _uuid(), ForeignKey("memory_revision.id"), nullable=True),
    Column("content_cipher", _BYTEA, nullable=False),
    Column("key_version", Integer, nullable=False),
    Column("fact_kind", Text, nullable=False),
    Column("confidence", Double, nullable=False),
    Column("valid_from", DateTime(timezone=True), nullable=True),
    Column("valid_to", DateTime(timezone=True), nullable=True),
    Column("reason", Text, nullable=False, server_default=text("''")),
    Column("actor", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint("key_version > 0", name="memory_revision_key_version_check"),
    CheckConstraint(
        "fact_kind IN ('explicit', 'inferred', 'verified_external')",
        name="memory_revision_fact_kind_check",
    ),
    CheckConstraint(
        "confidence >= 0 AND confidence <= 1", name="memory_revision_confidence_check"
    ),
    CheckConstraint("length(reason) <= 500", name="memory_revision_reason_check"),
    CheckConstraint(
        "actor IN ('user', 'memory_role', 'experience', 'neutral_calibration', 'system')",
        name="memory_revision_actor_check",
    ),
    CheckConstraint(
        "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
        name="memory_revision_check",
    ),
)

Index(
    "memory_revision_memory_created",
    memory_revision.c.memory_id,
    memory_revision.c.created_at,
    memory_revision.c.id,
)

memory_source = Table(
    "memory_source",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "memory_revision_id",
        _uuid(),
        ForeignKey("memory_revision.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("source_kind", Text, nullable=False),
    Column(
        "source_character_id",
        _uuid(),
        ForeignKey("character_bundle.id"),
        nullable=True,
    ),
    Column("conversation_id", _uuid(), nullable=True),
    Column("turn_id", _uuid(), nullable=True),
    Column("message_id", _uuid(), nullable=True),
    Column("ref_id", _uuid(), nullable=True),
    Column("source_time", DateTime(timezone=True), nullable=True),
    Column("citation_label", Text, nullable=False, server_default=text("''")),
    Column("source_deleted", Boolean, nullable=False, server_default=text("false")),
    CheckConstraint(
        "source_kind IN ('conversation', 'document', 'external', 'manual', 'system')",
        name="memory_source_source_kind_check",
    ),
    CheckConstraint(
        "length(citation_label) <= 200", name="memory_source_citation_label_check"
    ),
)

Index("memory_source_revision", memory_source.c.memory_revision_id)

memory_link = Table(
    "memory_link",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "from_memory_id",
        _uuid(),
        ForeignKey("memory.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "to_memory_id",
        _uuid(),
        ForeignKey("memory.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("kind", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "from_memory_id",
        "to_memory_id",
        "kind",
        name="memory_link_from_memory_id_to_memory_id_kind_key",
    ),
    CheckConstraint(
        "kind IN ('contradicts', 'merges', 'supersedes', 'related')",
        name="memory_link_kind_check",
    ),
)

Index("memory_link_from", memory_link.c.owner_id, memory_link.c.from_memory_id)
Index("memory_link_to", memory_link.c.owner_id, memory_link.c.to_memory_id)

deletion_tombstone = Table(
    "deletion_tombstone",
    metadata,
    Column("entity_type", Text, nullable=False),
    Column("entity_id", _uuid(), nullable=False),
    Column(
        "deleted_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("scope_kind", Text, nullable=False),
    Column("version", BigInteger, nullable=False),
    Column("propagation_state", Text, nullable=False, server_default=text("'pending'")),
    PrimaryKeyConstraint("entity_type", "entity_id"),
    CheckConstraint(
        "entity_type IN ('memory', 'conversation', 'message', 'character', "
        "'knowledge_document', 'knowledge_chunk', 'target', 'context_capture')",
        name="deletion_tombstone_entity_type_check",
    ),
    CheckConstraint(
        "scope_kind IN ('owner_shared', 'character')",
        name="deletion_tombstone_scope_kind_check",
    ),
    CheckConstraint("version > 0", name="deletion_tombstone_version_check"),
    CheckConstraint(
        "propagation_state IN ('pending', 'propagated')",
        name="deletion_tombstone_propagation_state_check",
    ),
)

# ---------------------------------------------------------------------------
# 0014_personality_history
# ---------------------------------------------------------------------------

personality_version = Table(
    "personality_version",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("version", Integer, nullable=False),
    Column("parent_version", Integer, nullable=True),
    Column(
        "tone_tags",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "tastes",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "habits",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "relationship_warmth",
        Double,
        nullable=False,
        server_default=text("0.5"),
    ),
    Column(
        "relationship_playfulness",
        Double,
        nullable=False,
        server_default=text("0.3"),
    ),
    Column(
        "relationship_formality",
        Double,
        nullable=False,
        server_default=text("0.5"),
    ),
    Column("editor", Text, nullable=False),
    Column("reason", Text, nullable=False, server_default=text("''")),
    Column("source_event_id", _uuid(), nullable=True, unique=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "persona_id", "version", name="personality_version_persona_id_version_key"
    ),
    CheckConstraint("version > 0", name="personality_version_version_check"),
    CheckConstraint(
        "relationship_warmth >= 0 AND relationship_warmth <= 1",
        name="personality_version_relationship_warmth_check",
    ),
    CheckConstraint(
        "relationship_playfulness >= 0 AND relationship_playfulness <= 1",
        name="personality_version_relationship_playfulness_check",
    ),
    CheckConstraint(
        "relationship_formality >= 0 AND relationship_formality <= 1",
        name="personality_version_relationship_formality_check",
    ),
    CheckConstraint(
        "editor IN ('user', 'experience', 'neutral_calibration')",
        name="personality_version_editor_check",
    ),
    CheckConstraint("length(reason) <= 500", name="personality_version_reason_check"),
)

Index(
    "personality_version_persona_created",
    personality_version.c.persona_id,
    personality_version.c.version.desc(),
)

personality_state = Table(
    "personality_state",
    metadata,
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("version", Integer, nullable=False),
    Column(
        "tone_tags",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "tastes",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "habits",
        _text_array(),
        nullable=False,
        server_default=text("ARRAY[]::text[]"),
    ),
    Column(
        "relationship_warmth",
        Double,
        nullable=False,
        server_default=text("0.5"),
    ),
    Column(
        "relationship_playfulness",
        Double,
        nullable=False,
        server_default=text("0.3"),
    ),
    Column(
        "relationship_formality",
        Double,
        nullable=False,
        server_default=text("0.5"),
    ),
    Column("window_started_at", DateTime(timezone=True), nullable=True),
    Column("window_warmth_delta", Double, nullable=False, server_default=text("0")),
    Column(
        "window_playfulness_delta", Double, nullable=False, server_default=text("0")
    ),
    Column("window_formality_delta", Double, nullable=False, server_default=text("0")),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    ForeignKeyConstraint(
        ["persona_id", "version"],
        ["personality_version.persona_id", "personality_version.version"],
        name="personality_state_persona_id_version_fkey",
    ),
    CheckConstraint("version > 0", name="personality_state_version_check"),
    CheckConstraint(
        "relationship_warmth >= 0 AND relationship_warmth <= 1",
        name="personality_state_relationship_warmth_check",
    ),
    CheckConstraint(
        "relationship_playfulness >= 0 AND relationship_playfulness <= 1",
        name="personality_state_relationship_playfulness_check",
    ),
    CheckConstraint(
        "relationship_formality >= 0 AND relationship_formality <= 1",
        name="personality_state_relationship_formality_check",
    ),
)

personality_base_version = Table(
    "personality_base_version",
    metadata,
    Column(
        "persona_id",
        _uuid(),
        ForeignKey("persona.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("version", Integer, nullable=False),
    Column("parent_version", Integer, nullable=True),
    Column("tone", Text, nullable=False),
    Column("system_prompt_cipher", _BYTEA, nullable=True),
    Column("system_prompt_key_version", Integer, nullable=True),
    Column("editor", Text, nullable=False),
    Column("reason", Text, nullable=False, server_default=text("''")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    PrimaryKeyConstraint("persona_id", "version"),
    CheckConstraint("version > 0", name="personality_base_version_version_check"),
    CheckConstraint(
        "length(tone) BETWEEN 1 AND 500", name="personality_base_version_tone_check"
    ),
    CheckConstraint(
        "editor IN ('initial', 'user', 'neutral_calibration')",
        name="personality_base_version_editor_check",
    ),
    CheckConstraint(
        "length(reason) <= 500", name="personality_base_version_reason_check"
    ),
    CheckConstraint(
        "(system_prompt_cipher IS NULL AND system_prompt_key_version IS NULL) "
        "OR (system_prompt_cipher IS NOT NULL AND system_prompt_key_version IS NOT NULL "
        "AND system_prompt_key_version > 0)",
        name="personality_base_prompt_envelope",
    ),
)

personality_calibration = Table(
    "personality_calibration",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column(
        "character_id",
        _uuid(),
        ForeignKey("character_bundle.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("idempotency_key", _uuid(), nullable=False),
    Column("request_hash", _BYTEA, nullable=False),
    Column("status", Text, nullable=False),
    Column("expected_version", Integer, nullable=False),
    Column("input_tone", Text, nullable=False),
    Column("input_system_prompt_cipher", _BYTEA, nullable=True),
    Column("input_system_prompt_key_version", Integer, nullable=True),
    Column("proposed_tone", Text, nullable=True),
    Column("proposed_system_prompt_cipher", _BYTEA, nullable=True),
    Column("proposed_system_prompt_key_version", Integer, nullable=True),
    Column("applied_character_version", Integer, nullable=True),
    Column("applied_base_version", Integer, nullable=True),
    Column("emotion_event_id", _uuid(), nullable=True),
    Column("error_code", Text, nullable=True),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint(
        "owner_id",
        "idempotency_key",
        name="personality_calibration_owner_id_idempotency_key_key",
    ),
    CheckConstraint(
        "status IN ('running', 'succeeded', 'failed')",
        name="personality_calibration_status_check",
    ),
    CheckConstraint(
        "expected_version > 0", name="personality_calibration_expected_version_check"
    ),
    CheckConstraint(
        "length(input_tone) BETWEEN 1 AND 500",
        name="personality_calibration_input_tone_check",
    ),
    CheckConstraint(
        "(input_system_prompt_cipher IS NULL AND input_system_prompt_key_version IS NULL) "
        "OR (input_system_prompt_cipher IS NOT NULL AND input_system_prompt_key_version IS NOT NULL "
        "AND input_system_prompt_key_version > 0)",
        name="personality_calibration_check",
    ),
    CheckConstraint(
        "(proposed_system_prompt_cipher IS NULL AND proposed_system_prompt_key_version IS NULL) "
        "OR (proposed_system_prompt_cipher IS NOT NULL AND proposed_system_prompt_key_version IS NOT NULL "
        "AND proposed_system_prompt_key_version > 0)",
        name="personality_calibration_check1",
    ),
)

Index(
    "personality_calibration_character_created",
    personality_calibration.c.owner_id,
    personality_calibration.c.character_id,
    personality_calibration.c.created_at.desc(),
    personality_calibration.c.id,
)

# ---------------------------------------------------------------------------
# 0016_retention_ephemeral
# ---------------------------------------------------------------------------

retention_policy = Table(
    "retention_policy",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False, unique=True),
    Column("retention_days", Integer, nullable=False),
    Column("archive_days", Integer, nullable=True),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    CheckConstraint(
        "retention_days BETWEEN 1 AND 3650",
        name="retention_policy_retention_days_check",
    ),
    CheckConstraint(
        "archive_days IS NULL OR archive_days BETWEEN 1 AND 3650",
        name="retention_policy_archive_days_check",
    ),
    CheckConstraint("version > 0", name="retention_policy_version_check"),
)

outbox = Table(
    "outbox",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("topic", Text, nullable=False),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", _uuid(), nullable=False),
    Column("payload", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Column("retry_state", Text, nullable=False, server_default=text("'pending'")),
    Column("trace_id", _uuid(), nullable=False),
)

Index(
    "outbox_unpublished",
    outbox.c.created_at,
    postgresql_where=text("published_at IS NULL"),
)
Index("outbox_entity", outbox.c.entity_type, outbox.c.entity_id)
Index("outbox_trace", outbox.c.trace_id)

# ---------------------------------------------------------------------------
# 0017_knowledge_hybrid_search
# ---------------------------------------------------------------------------

target = Table(
    "target",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("slug", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("notes_ciphertext", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column("status", Text, nullable=False, server_default=text("'active'")),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("id", "owner_id", name="target_id_owner_id_key"),
    CheckConstraint("length(slug) > 0", name="target_slug_check"),
    CheckConstraint(
        "kind IN ('host', 'service', 'container', 'database', 'network', 'endpoint')",
        name="target_kind_check",
    ),
    CheckConstraint("key_version > 0", name="target_key_version_check"),
    CheckConstraint("status IN ('active', 'deleted')", name="target_status_check"),
    CheckConstraint("version > 0", name="target_version_check"),
    CheckConstraint(
        "(status = 'deleted') = (deleted_at IS NOT NULL)", name="target_check"
    ),
    CheckConstraint(
        "(notes_ciphertext IS NULL) = (deleted_at IS NOT NULL)", name="target_check1"
    ),
    CheckConstraint(
        "(key_version IS NULL) = (deleted_at IS NOT NULL)", name="target_check2"
    ),
)

Index(
    "target_active_slug",
    target.c.owner_id,
    func.lower(target.c.slug),
    unique=True,
    postgresql_where=text("status = 'active'"),
)

target_dependency = Table(
    "target_dependency",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), nullable=False),
    Column("from_target_id", _uuid(), nullable=False),
    Column("to_target_id", _uuid(), nullable=False),
    Column("dependency_kind", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "owner_id",
        "from_target_id",
        "to_target_id",
        "dependency_kind",
        name="target_dependency_owner_id_from_target_id_to_target_id_depe_key",
    ),
    ForeignKeyConstraint(
        ["from_target_id", "owner_id"],
        ["target.id", "target.owner_id"],
        name="target_dependency_from_target_id_owner_id_fkey",
    ),
    ForeignKeyConstraint(
        ["to_target_id", "owner_id"],
        ["target.id", "target.owner_id"],
        name="target_dependency_to_target_id_owner_id_fkey",
    ),
    CheckConstraint(
        "dependency_kind IN ('depends_on', 'routes_to', 'backs_up', 'monitors', 'hosted_on')",
        name="target_dependency_dependency_kind_check",
    ),
    CheckConstraint("from_target_id <> to_target_id", name="target_dependency_check"),
)

embedding_space = Table(
    "embedding_space",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("provider_id", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("dimension", Integer, nullable=False),
    Column("metric", Text, nullable=False),
    Column("space_version", Integer, nullable=False),
    Column("index_version", Integer, nullable=False),
    Column("state", Text, nullable=False),
    Column("indexed_chunks", Integer, nullable=False),
    Column("total_chunks", Integer, nullable=False),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("activated_at", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "id",
        "owner_id",
        "dimension",
        "metric",
        name="embedding_space_id_owner_id_dimension_metric_key",
    ),
    UniqueConstraint(
        "owner_id", "space_version", name="embedding_space_owner_id_space_version_key"
    ),
    CheckConstraint(
        "dimension BETWEEN 1 AND 16000", name="embedding_space_dimension_check"
    ),
    CheckConstraint(
        "metric IN ('cosine', 'l2', 'ip')", name="embedding_space_metric_check"
    ),
    CheckConstraint("space_version > 0", name="embedding_space_space_version_check"),
    CheckConstraint("index_version > 0", name="embedding_space_index_version_check"),
    CheckConstraint(
        "state IN ('building', 'ready', 'active', 'failed', 'retired')",
        name="embedding_space_state_check",
    ),
    CheckConstraint("indexed_chunks >= 0", name="embedding_space_indexed_chunks_check"),
    CheckConstraint("total_chunks >= 0", name="embedding_space_total_chunks_check"),
)

Index(
    "embedding_space_active",
    embedding_space.c.owner_id,
    unique=True,
    postgresql_where=text("state = 'active'"),
)
Index(
    "embedding_space_building",
    embedding_space.c.owner_id,
    unique=True,
    postgresql_where=text("state = 'building'"),
)

knowledge_document = Table(
    "knowledge_document",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("area", Text, nullable=False),
    Column("scope_kind", Text, nullable=False),
    Column("character_id", _uuid(), nullable=True),
    Column("title_ciphertext", _BYTEA, nullable=False),
    Column("body_ciphertext", _BYTEA, nullable=False),
    Column("citation_ciphertext", _BYTEA, nullable=False),
    Column("key_version", Integer, nullable=False),
    Column("content_hash", Text, nullable=False),
    Column("fts_indexed_hash", Text, nullable=True),
    Column("index_version", Integer, nullable=False, server_default=text("1")),
    Column("version", BigInteger, nullable=False),
    Column("origin_ref", _uuid_array(), nullable=False),
    Column("source_kind", Text, nullable=False),
    Column("source_time", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("fact_kind", Text, nullable=False),
    Column("confidence", Double, nullable=False),
    Column("pinned", Boolean, nullable=False),
    Column("status", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("id", "owner_id", name="knowledge_document_id_owner_id_key"),
    UniqueConstraint(
        "id", "owner_id", "area", name="knowledge_document_id_owner_id_area_key"
    ),
    UniqueConstraint(
        "id",
        "owner_id",
        "area",
        "scope_kind",
        name="knowledge_document_id_owner_id_area_scope_kind_key",
    ),
    ForeignKeyConstraint(
        ["character_id", "owner_id"],
        ["character_bundle.id", "character_bundle.owner_id"],
        name="knowledge_document_character_id_owner_id_fkey",
    ),
    CheckConstraint(
        "area IN ('personal', 'knowledge', 'infrastructure', 'external', 'self')",
        name="knowledge_document_area_check",
    ),
    CheckConstraint(
        "scope_kind IN ('owner_shared', 'character')",
        name="knowledge_document_scope_kind_check",
    ),
    CheckConstraint("key_version > 0", name="knowledge_document_key_version_check"),
    CheckConstraint("index_version > 0", name="knowledge_document_index_version_check"),
    CheckConstraint("version > 0", name="knowledge_document_version_check"),
    CheckConstraint(
        "source_kind IN ('conversation', 'document', 'external', 'manual', 'system')",
        name="knowledge_document_source_kind_check",
    ),
    CheckConstraint(
        "fact_kind IN ('explicit', 'inferred', 'verified_external')",
        name="knowledge_document_fact_kind_check",
    ),
    CheckConstraint(
        "confidence BETWEEN 0 AND 1", name="knowledge_document_confidence_check"
    ),
    CheckConstraint(
        "status IN ('active', 'pending_review', 'archived', 'merged', 'deleted')",
        name="knowledge_document_status_check",
    ),
    CheckConstraint(
        "(scope_kind = 'owner_shared') = (character_id IS NULL)",
        name="knowledge_document_check",
    ),
    CheckConstraint(
        "area <> 'self' OR scope_kind = 'character'", name="knowledge_document_check1"
    ),
    CheckConstraint(
        "area <> 'infrastructure' OR scope_kind = 'owner_shared'",
        name="knowledge_document_check2",
    ),
    CheckConstraint(
        "(status = 'deleted') = (deleted_at IS NOT NULL)",
        name="knowledge_document_check3",
    ),
)

Index(
    "knowledge_document_scope",
    knowledge_document.c.owner_id,
    knowledge_document.c.area,
    knowledge_document.c.scope_kind,
    knowledge_document.c.character_id,
    knowledge_document.c.expires_at,
    postgresql_where=text("status = 'active' AND deleted_at IS NULL"),
)

knowledge_document_target = Table(
    "knowledge_document_target",
    metadata,
    Column("document_id", _uuid(), nullable=False),
    Column("owner_id", _uuid(), nullable=False),
    Column("target_id", _uuid(), nullable=False),
    Column("area", Text, nullable=False, server_default=text("'infrastructure'")),
    Column("scope_kind", Text, nullable=False, server_default=text("'owner_shared'")),
    PrimaryKeyConstraint("document_id", "target_id"),
    ForeignKeyConstraint(
        ["document_id", "owner_id", "area", "scope_kind"],
        [
            "knowledge_document.id",
            "knowledge_document.owner_id",
            "knowledge_document.area",
            "knowledge_document.scope_kind",
        ],
        name="knowledge_document_target_document_id_owner_id_area_scope__fkey",
    ),
    ForeignKeyConstraint(
        ["target_id", "owner_id"],
        ["target.id", "target.owner_id"],
        name="knowledge_document_target_target_id_owner_id_fkey",
    ),
    CheckConstraint(
        "area = 'infrastructure'", name="knowledge_document_target_area_check"
    ),
    CheckConstraint(
        "scope_kind = 'owner_shared'",
        name="knowledge_document_target_scope_kind_check",
    ),
)

Index(
    "knowledge_document_target_reverse",
    knowledge_document_target.c.owner_id,
    knowledge_document_target.c.target_id,
)

knowledge_chunk = Table(
    "knowledge_chunk",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), nullable=False),
    Column("area", Text, nullable=False),
    Column("document_id", _uuid(), nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("chunk_ciphertext", _BYTEA, nullable=False),
    Column("key_version", Integer, nullable=False),
    Column("chunk_hash", Text, nullable=False),
    Column("token_estimate", Integer, nullable=False),
    Column("index_version", Integer, nullable=False),
    UniqueConstraint(
        "area",
        "id",
        "owner_id",
        "document_id",
        name="knowledge_chunk_area_id_owner_id_document_id_key",
    ),
    UniqueConstraint(
        "document_id",
        "ordinal",
        name="knowledge_chunk_document_id_ordinal_key",
        deferrable=True,
        initially="DEFERRED",
    ),
    ForeignKeyConstraint(
        ["document_id", "owner_id", "area"],
        [
            "knowledge_document.id",
            "knowledge_document.owner_id",
            "knowledge_document.area",
        ],
        name="knowledge_chunk_document_id_owner_id_area_fkey",
    ),
    CheckConstraint("ordinal >= 0", name="knowledge_chunk_ordinal_check"),
    CheckConstraint("key_version > 0", name="knowledge_chunk_key_version_check"),
    CheckConstraint("token_estimate > 0", name="knowledge_chunk_token_estimate_check"),
    CheckConstraint("index_version > 0", name="knowledge_chunk_index_version_check"),
)

knowledge_conflict_link = Table(
    "knowledge_conflict_link",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), nullable=False),
    Column("from_document_id", _uuid(), nullable=False),
    Column("to_document_id", _uuid(), nullable=False),
    Column("kind", Text, nullable=False),
    Column("resolution_state", Text, nullable=False),
    Column("note_ciphertext", _BYTEA, nullable=False),
    Column("key_version", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["from_document_id", "owner_id"],
        ["knowledge_document.id", "knowledge_document.owner_id"],
        name="knowledge_conflict_link_from_document_id_owner_id_fkey",
    ),
    ForeignKeyConstraint(
        ["to_document_id", "owner_id"],
        ["knowledge_document.id", "knowledge_document.owner_id"],
        name="knowledge_conflict_link_to_document_id_owner_id_fkey",
    ),
    CheckConstraint(
        "kind IN ('contradicts', 'supersedes', 'merges', 'related')",
        name="knowledge_conflict_link_kind_check",
    ),
    CheckConstraint(
        "resolution_state IN ('open', 'resolved', 'dismissed')",
        name="knowledge_conflict_link_resolution_state_check",
    ),
    CheckConstraint(
        "key_version > 0", name="knowledge_conflict_link_key_version_check"
    ),
    CheckConstraint(
        "from_document_id <> to_document_id", name="knowledge_conflict_link_check"
    ),
)

knowledge_fts_index = Table(
    "knowledge_fts_index",
    metadata,
    Column("area", Text, nullable=False),
    Column("chunk_id", _uuid(), nullable=False),
    Column("owner_id", _uuid(), nullable=False),
    Column("document_id", _uuid(), nullable=False),
    Column("scope_kind", Text, nullable=False),
    Column("character_id", _uuid(), nullable=True),
    Column("tsv", TSVECTOR, nullable=False),
    PrimaryKeyConstraint("area", "chunk_id"),
    ForeignKeyConstraint(
        ["document_id", "owner_id", "area", "scope_kind"],
        [
            "knowledge_document.id",
            "knowledge_document.owner_id",
            "knowledge_document.area",
            "knowledge_document.scope_kind",
        ],
        name="knowledge_fts_index_document_id_owner_id_area_scope_kind_fkey",
    ),
    ForeignKeyConstraint(
        ["character_id", "owner_id"],
        ["character_bundle.id", "character_bundle.owner_id"],
        name="knowledge_fts_index_character_id_owner_id_fkey",
    ),
    ForeignKeyConstraint(
        ["area", "chunk_id", "owner_id", "document_id"],
        [
            "knowledge_chunk.area",
            "knowledge_chunk.id",
            "knowledge_chunk.owner_id",
            "knowledge_chunk.document_id",
        ],
        name="knowledge_fts_index_area_chunk_id_owner_id_document_id_fkey",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "scope_kind IN ('owner_shared', 'character')",
        name="knowledge_fts_index_scope_kind_check",
    ),
    CheckConstraint(
        "(scope_kind = 'owner_shared') = (character_id IS NULL)",
        name="knowledge_fts_index_check",
    ),
    postgresql_partition_by="LIST (area)",
)

Index("knowledge_fts_gin", knowledge_fts_index.c.tsv, postgresql_using="gin")
Index(
    "knowledge_fts_scope",
    knowledge_fts_index.c.owner_id,
    knowledge_fts_index.c.area,
    knowledge_fts_index.c.scope_kind,
    knowledge_fts_index.c.character_id,
    knowledge_fts_index.c.document_id,
)

search_vector = Table(
    "search_vector",
    metadata,
    Column("area", Text, nullable=False),
    Column("chunk_id", _uuid(), nullable=False),
    Column("owner_id", _uuid(), nullable=False),
    Column("document_id", _uuid(), nullable=False),
    Column("space_id", _uuid(), nullable=False),
    Column("dimension", Integer, nullable=False),
    Column("metric", Text, nullable=False),
    Column("embedding", VECTOR, nullable=False),
    PrimaryKeyConstraint("area", "space_id", "chunk_id"),
    ForeignKeyConstraint(
        ["area", "chunk_id", "owner_id", "document_id"],
        [
            "knowledge_chunk.area",
            "knowledge_chunk.id",
            "knowledge_chunk.owner_id",
            "knowledge_chunk.document_id",
        ],
        name="search_vector_area_chunk_id_owner_id_document_id_fkey",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["space_id", "owner_id", "dimension", "metric"],
        [
            "embedding_space.id",
            "embedding_space.owner_id",
            "embedding_space.dimension",
            "embedding_space.metric",
        ],
        name="search_vector_space_id_owner_id_dimension_metric_fkey",
    ),
    postgresql_partition_by="LIST (area)",
)

Index(
    "search_vector_prefilter",
    search_vector.c.owner_id,
    search_vector.c.area,
    search_vector.c.space_id,
    search_vector.c.document_id,
)
Index("search_vector_chunk", search_vector.c.area, search_vector.c.chunk_id)

# Views are created by the Alembic revision; the declarations below let the
# application address them through the shared metadata (no DDL is emitted).
v_active_fts_candidates = Table(
    "v_active_fts_candidates",
    metadata,
    Column("area", Text),
    Column("chunk_id", _uuid()),
    Column("owner_id", _uuid()),
    Column("document_id", _uuid()),
    Column("scope_kind", Text),
    Column("character_id", _uuid()),
    Column("tsv", TSVECTOR),
    Column("updated_at", DateTime(timezone=True)),
    Column("expires_at", DateTime(timezone=True)),
    Column("confidence", Double),
    Column("pinned", Boolean),
    Column("status", Text),
    Column("deleted_at", DateTime(timezone=True)),
    Column("chunk_hash", Text),
    Column("token_estimate", Integer),
    info={"view": True},
)

v_active_vector_candidates = Table(
    "v_active_vector_candidates",
    metadata,
    Column("area", Text),
    Column("chunk_id", _uuid()),
    Column("owner_id", _uuid()),
    Column("document_id", _uuid()),
    Column("space_id", _uuid()),
    Column("dimension", Integer),
    Column("metric", Text),
    Column("embedding", VECTOR),
    Column("scope_kind", Text),
    Column("character_id", _uuid()),
    Column("updated_at", DateTime(timezone=True)),
    Column("expires_at", DateTime(timezone=True)),
    Column("confidence", Double),
    Column("pinned", Boolean),
    Column("status", Text),
    Column("deleted_at", DateTime(timezone=True)),
    Column("chunk_hash", Text),
    Column("token_estimate", Integer),
    info={"view": True},
)

# ---------------------------------------------------------------------------
# 0018_notifications
# ---------------------------------------------------------------------------

notification = Table(
    "notification",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("severity", Text, nullable=False),
    Column("type", Text, nullable=False),
    Column("source_ref", Text, nullable=False),
    Column("redacted_summary", Text, nullable=False),
    Column("dedup_key", Text, nullable=False),
    Column("deep_link", Text, nullable=True),
    Column("status", Text, nullable=False, server_default=text("'unread'")),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("read_at", DateTime(timezone=True), nullable=True),
    Column("ack_at", DateTime(timezone=True), nullable=True),
    Column("delivered_at", DateTime(timezone=True), nullable=True),
    Column("renotify_count", Integer, nullable=False, server_default=text("0")),
    UniqueConstraint(
        "owner_id", "dedup_key", name="notification_owner_id_dedup_key_key"
    ),
    UniqueConstraint("id", "owner_id", name="notification_id_owner_id_key"),
    CheckConstraint(
        "severity IN ('CRITICAL', 'HIGH', 'NORMAL', 'LOW', 'SILENT')",
        name="notification_severity_check",
    ),
    CheckConstraint("length(type) > 0", name="notification_type_check"),
    CheckConstraint("length(source_ref) > 0", name="notification_source_ref_check"),
    CheckConstraint(
        "length(redacted_summary) > 0", name="notification_redacted_summary_check"
    ),
    CheckConstraint("length(dedup_key) > 0", name="notification_dedup_key_check"),
    CheckConstraint(
        "deep_link IS NULL OR (deep_link LIKE '/%' AND deep_link NOT LIKE '//%')",
        name="notification_deep_link_check",
    ),
    CheckConstraint(
        "status IN ('unread', 'read', 'acked')", name="notification_status_check"
    ),
    CheckConstraint("renotify_count >= 0", name="notification_renotify_count_check"),
    CheckConstraint(
        "(status = 'acked') = (ack_at IS NOT NULL)", name="notification_check"
    ),
    CheckConstraint(
        "read_at IS NOT NULL OR status = 'unread'", name="notification_check1"
    ),
)

Index(
    "notification_inbox",
    notification.c.owner_id,
    notification.c.created_at.desc(),
    notification.c.id,
)
Index(
    "notification_unread",
    notification.c.owner_id,
    notification.c.created_at.desc(),
    postgresql_where=text("status <> 'acked'"),
)
Index(
    "notification_unacked_critical",
    notification.c.owner_id,
    notification.c.created_at,
    postgresql_where=text("severity = 'CRITICAL' AND ack_at IS NULL"),
)

notification_delivery = Table(
    "notification_delivery",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("notification_id", _uuid(), nullable=False),
    Column("owner_id", _uuid(), nullable=False),
    Column("channel", Text, nullable=False),
    Column("destination_ref", Text, nullable=True),
    Column("attempt", Integer, nullable=False, server_default=text("1")),
    Column("status", Text, nullable=False),
    Column("provider_id", Text, nullable=True),
    Column("sent_at", DateTime(timezone=True), nullable=True),
    Column("retry_at", DateTime(timezone=True), nullable=True),
    Column("error_redacted", Text, nullable=True),
    ForeignKeyConstraint(
        ["notification_id", "owner_id"],
        ["notification.id", "notification.owner_id"],
        name="notification_delivery_notification_id_owner_id_fkey",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "channel IN ('inbox', 'push', 'smtp', 'webhook', 'mqtt')",
        name="notification_delivery_channel_check",
    ),
    CheckConstraint("attempt > 0", name="notification_delivery_attempt_check"),
    CheckConstraint(
        "status IN ('pending', 'sent', 'failed', 'timeout', 'rejected', "
        "'deferred', 'unknown')",
        name="notification_delivery_status_check",
    ),
    CheckConstraint(
        "(status = 'sent') = (sent_at IS NOT NULL)",
        name="notification_delivery_check",
    ),
)

Index(
    "notification_delivery_notification",
    notification_delivery.c.notification_id,
    notification_delivery.c.owner_id,
    notification_delivery.c.attempt,
)

push_subscription = Table(
    "push_subscription",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("device_id", Text, nullable=False),
    Column("endpoint_cipher", _BYTEA, nullable=False),
    Column("endpoint_key_version", Integer, nullable=False),
    Column("key_cipher", _BYTEA, nullable=False),
    Column("key_key_version", Integer, nullable=False),
    Column("endpoint_hash", Text, nullable=False),
    Column("active", Boolean, nullable=False, server_default=text("true")),
    Column("last_error", Text, nullable=True),
    Column("failure_count", Integer, nullable=False, server_default=text("0")),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "owner_id", "endpoint_hash", name="push_subscription_owner_id_endpoint_hash_key"
    ),
    UniqueConstraint("id", "owner_id", name="push_subscription_id_owner_id_key"),
    CheckConstraint("length(device_id) > 0", name="push_subscription_device_id_check"),
    CheckConstraint(
        "endpoint_key_version > 0", name="push_subscription_endpoint_key_version_check"
    ),
    CheckConstraint(
        "key_key_version > 0", name="push_subscription_key_key_version_check"
    ),
    CheckConstraint(
        "length(endpoint_hash) > 0", name="push_subscription_endpoint_hash_check"
    ),
    CheckConstraint("failure_count >= 0", name="push_subscription_failure_count_check"),
)

Index(
    "push_subscription_device",
    push_subscription.c.owner_id,
    push_subscription.c.device_id,
    unique=True,
)
Index(
    "push_subscription_active",
    push_subscription.c.owner_id,
    postgresql_where=text("active"),
)

# ---------------------------------------------------------------------------
# 0019_mail_accounts
# ---------------------------------------------------------------------------

mail_account = Table(
    "mail_account",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("label", Text, nullable=False),
    Column("mode", Text, nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column("access_read", Boolean, nullable=False, server_default=text("false")),
    Column("access_write", Boolean, nullable=False, server_default=text("false")),
    Column("smtp_host", Text, nullable=True),
    Column("smtp_port", Integer, nullable=True),
    Column("smtp_tls", Boolean, nullable=False, server_default=text("true")),
    Column("smtp_username_cipher", _BYTEA, nullable=True),
    Column("smtp_username_key_version", Integer, nullable=True),
    Column("smtp_password_cipher", _BYTEA, nullable=True),
    Column("smtp_password_key_version", Integer, nullable=True),
    Column("imap_host", Text, nullable=True),
    Column("imap_port", Integer, nullable=True),
    Column("imap_tls", Boolean, nullable=False, server_default=text("true")),
    Column("imap_username_cipher", _BYTEA, nullable=True),
    Column("imap_username_key_version", Integer, nullable=True),
    Column("imap_password_cipher", _BYTEA, nullable=True),
    Column("imap_password_key_version", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("owner_id", "label", name="mail_account_owner_id_label_key"),
    UniqueConstraint("id", "owner_id", name="mail_account_id_owner_id_key"),
    CheckConstraint("length(label) > 0", name="mail_account_label_check"),
    CheckConstraint(
        "mode IN ('smtp_imap', 'smtp', 'imap')", name="mail_account_mode_check"
    ),
    CheckConstraint(
        "smtp_port IS NULL OR (smtp_port > 0 AND smtp_port <= 65535)",
        name="mail_account_smtp_port_check",
    ),
    CheckConstraint(
        "smtp_username_key_version IS NULL OR smtp_username_key_version > 0",
        name="mail_account_smtp_username_key_version_check",
    ),
    CheckConstraint(
        "smtp_password_key_version IS NULL OR smtp_password_key_version > 0",
        name="mail_account_smtp_password_key_version_check",
    ),
    CheckConstraint(
        "imap_port IS NULL OR (imap_port > 0 AND imap_port <= 65535)",
        name="mail_account_imap_port_check",
    ),
    CheckConstraint(
        "imap_username_key_version IS NULL OR imap_username_key_version > 0",
        name="mail_account_imap_username_key_version_check",
    ),
    CheckConstraint(
        "imap_password_key_version IS NULL OR imap_password_key_version > 0",
        name="mail_account_imap_password_key_version_check",
    ),
    CheckConstraint(
        "mode <> 'smtp_imap' OR (smtp_host IS NOT NULL AND imap_host IS NOT NULL)",
        name="mail_account_check",
    ),
    CheckConstraint(
        "mode <> 'smtp' OR smtp_host IS NOT NULL", name="mail_account_check1"
    ),
    CheckConstraint(
        "mode <> 'imap' OR imap_host IS NOT NULL", name="mail_account_check2"
    ),
    CheckConstraint(
        "(smtp_username_cipher IS NULL) = (smtp_username_key_version IS NULL)",
        name="mail_account_check3",
    ),
    CheckConstraint(
        "(smtp_password_cipher IS NULL) = (smtp_password_key_version IS NULL)",
        name="mail_account_check4",
    ),
    CheckConstraint(
        "(imap_username_cipher IS NULL) = (imap_username_key_version IS NULL)",
        name="mail_account_check5",
    ),
    CheckConstraint(
        "(imap_password_cipher IS NULL) = (imap_password_key_version IS NULL)",
        name="mail_account_check6",
    ),
)

Index(
    "mail_account_owner",
    mail_account.c.owner_id,
    mail_account.c.created_at,
    mail_account.c.id,
)

mail_recipient_allowlist = Table(
    "mail_recipient_allowlist",
    metadata,
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("address", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("owner_id", "address"),
    CheckConstraint(
        "length(address) > 0 AND address = lower(address)",
        name="mail_recipient_allowlist_address_check",
    ),
)

# ---------------------------------------------------------------------------
# 0020_mcp_integrations
# ---------------------------------------------------------------------------

integration = Table(
    "integration",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("label", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("source", Text, nullable=False, server_default=text("'user'")),
    Column("endpoint", Text, nullable=True),
    Column("command", Text, nullable=True),
    Column("args", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("cwd", Text, nullable=True),
    Column("secret_ref", Text, nullable=True),
    Column("auth_type", Text, nullable=False, server_default=text("'none'")),
    Column("auth_header", Text, nullable=True),
    Column("auth_query_param", Text, nullable=True),
    Column(
        "oauth2_flow", Text, nullable=False, server_default=text("'client_credentials'")
    ),
    Column("oauth2_authorization_url", Text, nullable=True),
    Column("oauth2_token_url", Text, nullable=True),
    Column("oauth2_client_id", Text, nullable=True),
    Column("oauth2_scope", Text, nullable=True),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column("config_schema", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("server_fingerprint", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("owner_id", "label", name="integration_owner_id_label_key"),
    UniqueConstraint("id", "owner_id", name="integration_id_owner_id_key"),
    CheckConstraint("length(label) > 0", name="integration_label_check"),
    CheckConstraint(
        "kind IN ('mcp_stdio', 'mcp_http', 'native')", name="integration_kind_check"
    ),
    CheckConstraint("source IN ('user', 'bundled')", name="integration_source_check"),
    CheckConstraint(
        "kind <> 'mcp_http' OR endpoint IS NOT NULL",
        name="integration_http_endpoint_check",
    ),
    CheckConstraint(
        "kind <> 'mcp_stdio' OR command IS NOT NULL",
        name="integration_stdio_command_check",
    ),
    CheckConstraint(
        "auth_type IN ('none', 'bearer', 'oauth2', 'header', 'query')",
        name="integration_auth_type_check",
    ),
    CheckConstraint(
        "oauth2_flow IN ('client_credentials', 'authorization_code')",
        name="integration_oauth2_flow_check",
    ),
)

Index(
    "integration_owner",
    integration.c.owner_id,
    integration.c.created_at,
    integration.c.id,
)

integration_tool = Table(
    "integration_tool",
    metadata,
    Column(
        "integration_id",
        _uuid(),
        ForeignKey("integration.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("name", Text, primary_key=True),
    Column("description", Text, nullable=False, server_default=text("''")),
    Column("schema_hash", Text, nullable=False, server_default=text("''")),
    Column("input_schema", JSONB, nullable=True),
    Column("output_schema", JSONB, nullable=True),
    Column("effect", Text, nullable=False, server_default=text("'server_write'")),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    CheckConstraint("length(name) > 0", name="integration_tool_name_check"),
    CheckConstraint("length(effect) > 0", name="integration_tool_effect_check"),
)

integration_prompt = Table(
    "integration_prompt",
    metadata,
    Column(
        "integration_id",
        _uuid(),
        ForeignKey("integration.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("name", Text, primary_key=True),
    Column("title", Text, nullable=False, server_default=text("''")),
    Column("description", Text, nullable=False, server_default=text("''")),
    Column(
        "arguments",
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    ),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    CheckConstraint("length(name) > 0", name="integration_prompt_name_check"),
    CheckConstraint(
        "jsonb_typeof(arguments) = 'array'",
        name="integration_prompt_arguments_check",
    ),
)

integration_resource = Table(
    "integration_resource",
    metadata,
    Column(
        "integration_id",
        _uuid(),
        ForeignKey("integration.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("uri", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("title", Text, nullable=False, server_default=text("''")),
    Column("description", Text, nullable=False, server_default=text("''")),
    Column("mime_type", Text, nullable=True),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    CheckConstraint("length(uri) > 0", name="integration_resource_uri_check"),
    CheckConstraint("length(name) > 0", name="integration_resource_name_check"),
)

integration_resource_template = Table(
    "integration_resource_template",
    metadata,
    Column(
        "integration_id",
        _uuid(),
        ForeignKey("integration.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("uri_template", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("title", Text, nullable=False, server_default=text("''")),
    Column("description", Text, nullable=False, server_default=text("''")),
    Column("mime_type", Text, nullable=True),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    CheckConstraint(
        "length(uri_template) > 0",
        name="integration_resource_template_uri_template_check",
    ),
    CheckConstraint(
        "length(name) > 0",
        name="integration_resource_template_name_check",
    ),
)

widget_registry = Table(
    "widget_registry",
    metadata,
    Column(
        "integration_id",
        _uuid(),
        ForeignKey("integration.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("widget_id", Text, primary_key=True),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("mode", Text, nullable=False),
    Column("template_or_guideline", Text, nullable=False),
    Column("template_hash", Text, nullable=False),
    Column("params_schema", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("enabled", Boolean, nullable=False, server_default=text("true")),
    Column("tool_name", Text, nullable=True),
    Column("origin", Text, nullable=False, server_default=text("'mcp'")),
    Column("schema_fingerprint", Text, nullable=False, server_default=text("''")),
    CheckConstraint("length(widget_id) > 0", name="widget_registry_widget_id_check"),
    CheckConstraint("version > 0", name="widget_registry_version_check"),
    CheckConstraint(
        "mode IN ('template', 'guideline')", name="widget_registry_mode_check"
    ),
    CheckConstraint(
        "origin IN ('mcp', 'neutral')", name="widget_registry_origin_check"
    ),
    CheckConstraint(
        "tool_name IS NULL OR length(tool_name) > 0",
        name="widget_registry_tool_name_check",
    ),
    CheckConstraint(
        "(origin = 'neutral' AND tool_name IS NOT NULL AND mode = 'template') "
        "OR (origin = 'mcp' AND tool_name IS NULL)",
        name="widget_registry_origin_tool_check",
    ),
    UniqueConstraint(
        "integration_id", "tool_name", name="widget_registry_integration_tool_key"
    ),
)

# ---------------------------------------------------------------------------
# 0026_character_speech_profile
# ---------------------------------------------------------------------------

character_speech_profile = Table(
    "character_speech_profile",
    metadata,
    Column("character_id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), nullable=False),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("profile", JSONB, nullable=False),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    ForeignKeyConstraint(
        ["character_id", "owner_id"],
        ["character_bundle.id", "character_bundle.owner_id"],
        name="character_speech_profile_character_id_owner_id_fkey",
        ondelete="CASCADE",
    ),
    CheckConstraint("version > 0", name="character_speech_profile_version_check"),
    CheckConstraint(
        "jsonb_typeof(profile) = 'object' AND profile ? 'schema_version' "
        "AND profile->>'schema_version' = '1.0'",
        name="character_speech_profile_profile_check",
    ),
)

# ---------------------------------------------------------------------------
# 0029_jobs_and_agent_runs
# ---------------------------------------------------------------------------

job_sequence_seq = Sequence("job_sequence_seq", metadata=metadata)

job = Table(
    "job",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("trace_id", Text, nullable=True),
    Column("parent_job_id", _uuid(), ForeignKey("job.id"), nullable=True),
    Column("origin_character_id", _uuid(), nullable=True),
    Column("scope_kind", Text, nullable=False, server_default=text("'owner_shared'")),
    Column("bundle_version", Integer, nullable=True),
    Column("generation_id", _uuid(), nullable=True),
    Column("priority_base", Integer, nullable=False),
    Column("priority_effective", Integer, nullable=False),
    Column("state", Text, nullable=False),
    Column("idempotency_key", Text, nullable=False),
    Column("request_hash", Text, nullable=False),
    Column("due_at", DateTime(timezone=True), nullable=True),
    Column("next_attempt_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("max_attempts", Integer, nullable=False),
    Column("lease_owner", Text, nullable=True),
    Column("lease_epoch", BigInteger, nullable=False, server_default=text("0")),
    Column("lease_until", DateTime(timezone=True), nullable=True),
    Column("deadline", DateTime(timezone=True), nullable=True),
    Column("budget", JSONB(none_as_null=True), nullable=True),
    Column(
        "usage",
        JSONB,
        nullable=False,
        server_default=literal_column("""'{}'::jsonb"""),
    ),
    Column("checkpoint_ref", Text, nullable=True),
    Column(
        "payload",
        JSONB,
        nullable=False,
        server_default=literal_column("""'{}'::jsonb"""),
    ),
    Column("payload_ref", Text, nullable=True),
    Column("last_error_code", Text, nullable=True),
    Column("request_id", Text, nullable=True),
    Column("paused_reason", Text, nullable=True),
    Column("cancel_reason", Text, nullable=True),
    Column("result_ref", Text, nullable=True),
    Column("sequence", BigInteger, nullable=False),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint(
        "owner_id", "idempotency_key", name="job_owner_id_idempotency_key_key"
    ),
    UniqueConstraint("sequence", name="job_sequence_key"),
    CheckConstraint(
        "scope_kind IN ('owner_shared', 'character')", name="job_scope_kind_check"
    ),
    CheckConstraint(
        "state IN ('queued', 'running', 'paused', 'retry_wait', "
        "'cancel_pending', 'cancelled', 'succeeded', 'failed', 'dead_letter')",
        name="job_state_check",
    ),
    CheckConstraint("priority_base BETWEEN 0 AND 6", name="job_priority_base_check"),
    CheckConstraint(
        "priority_effective BETWEEN 0 AND 6", name="job_priority_effective_check"
    ),
    CheckConstraint(
        "priority_effective <= priority_base", name="job_priority_order_check"
    ),
    CheckConstraint(
        "priority_effective >= 1 OR priority_base = 0",
        name="job_priority_aging_check",
    ),
    CheckConstraint(
        "(state IN ('running', 'cancel_pending')) = "
        "(lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
        name="job_lease_state_check",
    ),
    CheckConstraint("attempts >= 0", name="job_attempts_check"),
    CheckConstraint("max_attempts >= 1", name="job_max_attempts_check"),
    CheckConstraint("lease_epoch >= 0", name="job_lease_epoch_check"),
    CheckConstraint("version > 0", name="job_version_check"),
    CheckConstraint(
        "budget IS NULL OR jsonb_typeof(budget) = 'object'", name="job_budget_check"
    ),
    CheckConstraint("jsonb_typeof(usage) = 'object'", name="job_usage_check"),
    CheckConstraint("jsonb_typeof(payload) = 'object'", name="job_payload_check"),
    CheckConstraint(
        "parent_job_id IS NULL OR parent_job_id <> id",
        name="job_parent_not_self_check",
    ),
)

Index(
    "job_claim",
    job.c.owner_id,
    job.c.state,
    job.c.priority_effective,
    job.c.sequence,
    postgresql_where=text("state IN ('queued', 'retry_wait')"),
)
Index("job_owner_state", job.c.owner_id, job.c.state)
Index(
    "job_lease",
    job.c.lease_until,
    postgresql_where=text("state IN ('running', 'cancel_pending')"),
)
Index(
    "job_parent",
    job.c.parent_job_id,
    postgresql_where=text("parent_job_id IS NOT NULL"),
)

job_attempt = Table(
    "job_attempt",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "job_id",
        _uuid(),
        ForeignKey("job.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("attempt_no", Integer, nullable=False),
    Column("worker_id", Text, nullable=False),
    Column("lease_epoch", BigInteger, nullable=False),
    Column("status", Text, nullable=False),
    Column(
        "started_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    Column("error_code", Text, nullable=True),
    Column(
        "usage",
        JSONB,
        nullable=False,
        server_default=literal_column("""'{}'::jsonb"""),
    ),
    UniqueConstraint("job_id", "attempt_no", name="job_attempt_job_id_attempt_no_key"),
    CheckConstraint(
        "status IN ('running', 'succeeded', 'failed', 'cancelled', 'paused', "
        "'unknown')",
        name="job_attempt_status_check",
    ),
    CheckConstraint(
        "(status = 'running') = (ended_at IS NULL)", name="job_attempt_running_check"
    ),
    CheckConstraint("attempt_no >= 1", name="job_attempt_attempt_no_check"),
    CheckConstraint("lease_epoch >= 1", name="job_attempt_lease_epoch_check"),
    CheckConstraint("jsonb_typeof(usage) = 'object'", name="job_attempt_usage_check"),
)

agent_run = Table(
    "agent_run",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("trace_id", Text, nullable=False),
    Column(
        "job_id",
        _uuid(),
        ForeignKey("job.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("role", Text, nullable=False),
    Column("prompt_version", Integer, nullable=False),
    Column("prompt_hash", Text, nullable=False),
    Column(
        "input_refs",
        JSONB,
        nullable=False,
        server_default=literal_column("""'[]'::jsonb"""),
    ),
    Column("sanitized_result", JSONB, nullable=True),
    Column("status", Text, nullable=False),
    Column("error_code", Text, nullable=True),
    Column("provider_request_id", Text, nullable=True),
    Column(
        "started_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "role IN ('main', 'infrastructure', 'secretary', 'research', 'memory', "
        "'emotion', 'proactive')",
        name="agent_run_role_check",
    ),
    CheckConstraint(
        "status IN ('started', 'succeeded', 'failed', 'cancelled')",
        name="agent_run_status_check",
    ),
    CheckConstraint(
        "(status = 'started') = (ended_at IS NULL)", name="agent_run_ended_check"
    ),
    CheckConstraint("prompt_version >= 1", name="agent_run_prompt_version_check"),
    CheckConstraint(
        "jsonb_typeof(input_refs) = 'array'", name="agent_run_input_refs_check"
    ),
)

Index("agent_run_job", agent_run.c.job_id)
Index("agent_run_trace", agent_run.c.trace_id)
Index(
    "agent_run_provider_request",
    agent_run.c.provider_request_id,
    postgresql_where=text("provider_request_id IS NOT NULL"),
)

inbox_consumption = Table(
    "inbox_consumption",
    metadata,
    Column("consumer", Text, nullable=False),
    Column("event_id", Text, nullable=False),
    Column(
        "processed_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    PrimaryKeyConstraint("consumer", "event_id"),
)

# ---------------------------------------------------------------------------
# 0030_realtime_event_stream
# ---------------------------------------------------------------------------

realtime_event = Table(
    "realtime_event",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("seq", BigInteger, nullable=False),
    Column("schema_version", Integer, nullable=False, server_default=text("1")),
    Column("type", Text, nullable=False),
    Column("stream_id", _uuid(), nullable=False),
    Column("trace_id", _uuid(), nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "payload",
        JSONB,
        nullable=False,
        server_default=literal_column("""'{}'::jsonb"""),
    ),
    Column("dedup_key", Text, nullable=True),
    UniqueConstraint("owner_id", "seq", name="realtime_event_owner_id_seq_key"),
    CheckConstraint("schema_version = 1", name="realtime_event_schema_version_check"),
    CheckConstraint(
        "type IN ('emotion.updated', 'notification.created', "
        "'notification.read', 'notification.ack', 'conversation.changed', "
        "'character.changed')",
        name="realtime_event_type_check",
    ),
    CheckConstraint("seq >= 1", name="realtime_event_seq_check"),
    CheckConstraint(
        "jsonb_typeof(payload) = 'object'", name="realtime_event_payload_check"
    ),
    CheckConstraint(
        "dedup_key IS NULL OR length(dedup_key) > 0",
        name="realtime_event_dedup_key_check",
    ),
)

Index(
    "realtime_event_owner_dedup",
    realtime_event.c.owner_id,
    realtime_event.c.type,
    realtime_event.c.dedup_key,
    unique=True,
    postgresql_where=text("dedup_key IS NOT NULL"),
)
Index(
    "realtime_event_owner_occurred",
    realtime_event.c.owner_id,
    realtime_event.c.occurred_at,
)

# ---------------------------------------------------------------------------
# 0031_context_capture (ADR-032 / FR-13)
# ---------------------------------------------------------------------------

context_capture = Table(
    "context_capture",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("stream_kind", Text, nullable=False),
    Column("stream_id", _uuid(), nullable=False),
    Column("turn_id", _uuid(), nullable=False),
    Column("trace_id", _uuid(), nullable=False),
    Column("request_id", _uuid(), nullable=False),
    Column("model", Text, nullable=False),
    Column("provider_id", _uuid(), nullable=True),
    Column("provider_key", Text, nullable=True),
    Column("core_prompt_version", Integer, nullable=False),
    Column("prompt_hash", Text, nullable=False),
    Column("character_id", _uuid(), nullable=True),
    Column("character_name", Text, nullable=True),
    Column("bundle_version", Integer, nullable=True),
    Column("outcome", Text, nullable=False),
    Column("error_code", Text, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True), nullable=False),
    Column("input_tokens", Integer, nullable=False, server_default=text("0")),
    Column("output_tokens", Integer, nullable=False, server_default=text("0")),
    Column("total_tokens", Integer, nullable=False, server_default=text("0")),
    Column("usage_measured", Boolean, nullable=False, server_default=text("true")),
    Column("pricing_version", Integer, nullable=True),
    Column("components_cipher", _BYTEA, nullable=True),
    Column("key_version", Integer, nullable=True),
    Column(
        "capture_status",
        Text,
        nullable=False,
        server_default=text("'captured'"),
    ),
    Column("missing_reason", Text, nullable=True),
    Column("truncated", Boolean, nullable=False, server_default=text("false")),
    Column("truncation_reason", Text, nullable=True),
    Column("stored_bytes", Integer, nullable=False, server_default=text("0")),
    Column(
        "recalled_memory_ids",
        _uuid_array(),
        nullable=False,
        server_default=text("'{}'::uuid[]"),
    ),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "stream_kind IN ('conversation', 'agentic_task_run')",
        name="context_capture_stream_kind_check",
    ),
    CheckConstraint(
        "outcome IN ('succeeded', 'failed', 'cancelled')",
        name="context_capture_outcome_check",
    ),
    CheckConstraint(
        "core_prompt_version > 0",
        name="context_capture_core_prompt_version_check",
    ),
    CheckConstraint(
        "length(prompt_hash) > 0", name="context_capture_prompt_hash_check"
    ),
    CheckConstraint("length(model) > 0", name="context_capture_model_check"),
    CheckConstraint("input_tokens >= 0", name="context_capture_input_tokens_check"),
    CheckConstraint("output_tokens >= 0", name="context_capture_output_tokens_check"),
    CheckConstraint("total_tokens >= 0", name="context_capture_total_tokens_check"),
    CheckConstraint(
        "key_version IS NULL OR key_version > 0",
        name="context_capture_key_version_check",
    ),
    CheckConstraint(
        "error_code IS NULL OR length(error_code) > 0",
        name="context_capture_error_code_check",
    ),
    CheckConstraint(
        "capture_status IN ('captured', 'missing')",
        name="context_capture_capture_status_check",
    ),
    CheckConstraint(
        "(capture_status = 'missing' AND missing_reason IS NOT NULL AND "
        "missing_reason IN ('write_failed', 'store_unavailable')) OR "
        "(capture_status = 'captured' AND missing_reason IS NULL)",
        name="context_capture_missing_reason_check",
    ),
    CheckConstraint(
        "(truncated = false AND truncation_reason IS NULL) OR "
        "(truncated = true AND truncation_reason IS NOT NULL AND "
        "truncation_reason = 'step_size_limit')",
        name="context_capture_truncation_check",
    ),
    CheckConstraint(
        "stored_bytes >= 0",
        name="context_capture_stored_bytes_check",
    ),
    CheckConstraint(
        "deleted_at IS NOT NULL OR "
        "(capture_status = 'captured' AND components_cipher IS NOT NULL AND "
        "key_version IS NOT NULL AND key_version > 0 AND stored_bytes > 0) OR "
        "(capture_status = 'missing' AND components_cipher IS NULL AND "
        "key_version IS NULL AND stored_bytes = 0 AND truncated = false AND "
        "truncation_reason IS NULL)",
        name="context_capture_payload_check",
    ),
)

Index(
    "context_capture_owner_stream",
    context_capture.c.owner_id,
    context_capture.c.stream_kind,
    context_capture.c.stream_id,
    context_capture.c.started_at,
)
Index(
    "context_capture_owner_started",
    context_capture.c.owner_id,
    context_capture.c.started_at,
)
Index(
    "context_capture_owner_request",
    context_capture.c.owner_id,
    context_capture.c.request_id,
)
Index(
    "context_capture_memory_ids",
    context_capture.c.recalled_memory_ids,
    postgresql_using="gin",
)
Index(
    "context_capture_owner_active_started",
    context_capture.c.owner_id,
    context_capture.c.started_at,
    context_capture.c.id,
    postgresql_where=text("deleted_at IS NULL"),
)

# ---------------------------------------------------------------------------
# 0032_active_character (CSI-07 / issue #50)
# ---------------------------------------------------------------------------

active_character = Table(
    "active_character",
    metadata,
    Column(
        "owner_id",
        _uuid(),
        ForeignKey("owner.id", name="active_character_owner_id_fkey"),
        primary_key=True,
    ),
    Column("character_id", _uuid(), nullable=False),
    Column("bundle_version", Integer, nullable=False),
    Column("generation_id", _uuid(), nullable=False),
    Column("epoch", BigInteger, nullable=False),
    Column("version", BigInteger, nullable=False),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    ForeignKeyConstraint(
        ["character_id", "owner_id"],
        ["character_bundle.id", "character_bundle.owner_id"],
        name="active_character_character_id_owner_id_fkey",
    ),
    CheckConstraint("bundle_version > 0", name="active_character_bundle_version_check"),
    CheckConstraint("epoch >= 1", name="active_character_epoch_check"),
    CheckConstraint("version >= 1", name="active_character_version_check"),
)

character_activation = Table(
    "character_activation",
    metadata,
    Column("owner_id", _uuid(), nullable=False),
    Column("idempotency_key", _uuid(), nullable=False),
    Column("request_hash", _BYTEA, nullable=False),
    Column("character_id", _uuid(), nullable=False),
    Column("bundle_version", Integer, nullable=False),
    Column("generation_id", _uuid(), nullable=False),
    Column("epoch", BigInteger, nullable=False),
    Column("active_version", BigInteger, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    PrimaryKeyConstraint(
        "owner_id", "idempotency_key", name="character_activation_pkey"
    ),
    ForeignKeyConstraint(
        ["character_id", "owner_id"],
        ["character_bundle.id", "character_bundle.owner_id"],
        name="character_activation_character_id_owner_id_fkey",
    ),
    CheckConstraint(
        "octet_length(request_hash) = 32",
        name="character_activation_request_hash_check",
    ),
    CheckConstraint(
        "bundle_version > 0", name="character_activation_bundle_version_check"
    ),
    CheckConstraint("epoch >= 1", name="character_activation_epoch_check"),
    CheckConstraint(
        "active_version >= 1", name="character_activation_active_version_check"
    ),
)

# ---------------------------------------------------------------------------
# 0033_notification_channels
# ---------------------------------------------------------------------------

notification_channel = Table(
    "notification_channel",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=text("false")),
    Column("config", JSONB, nullable=False),
    Column("secret_cipher", _BYTEA, nullable=True),
    Column("secret_key_version", Integer, nullable=True),
    Column("version", BigInteger, nullable=False, server_default=text("1")),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    UniqueConstraint("owner_id", "kind", name="notification_channel_owner_id_kind_key"),
    CheckConstraint(
        "kind IN ('smtp', 'webhook', 'mqtt')",
        name="notification_channel_kind_check",
    ),
    CheckConstraint(
        "jsonb_typeof(config) = 'object'",
        name="notification_channel_config_check",
    ),
    CheckConstraint(
        "(secret_cipher IS NULL AND secret_key_version IS NULL) "
        "OR (secret_cipher IS NOT NULL AND secret_key_version IS NOT NULL "
        "AND secret_key_version > 0)",
        name="notification_channel_secret_check",
    ),
    CheckConstraint("version > 0", name="notification_channel_version_check"),
)

notification_delivery_task = Table(
    "notification_delivery_task",
    metadata,
    Column("id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), nullable=False),
    Column("notification_id", _uuid(), nullable=False),
    Column("channel", Text, nullable=False),
    Column("destination_ref", Text, nullable=False),
    Column("state", Text, nullable=False, server_default=text("'pending'")),
    Column("attempt_count", Integer, nullable=False, server_default=text("0")),
    Column("max_attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True), nullable=False),
    Column("lease_owner", Text, nullable=True),
    Column("lease_until", DateTime(timezone=True), nullable=True),
    Column("lease_epoch", BigInteger, nullable=False, server_default=text("0")),
    Column("sent_at", DateTime(timezone=True), nullable=True),
    Column("last_error_code", Text, nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    ForeignKeyConstraint(
        ["notification_id", "owner_id"],
        ["notification.id", "notification.owner_id"],
        name="notification_delivery_task_notification_id_owner_id_fkey",
        ondelete="CASCADE",
    ),
    UniqueConstraint(
        "owner_id",
        "notification_id",
        "channel",
        "destination_ref",
        name="notification_delivery_task_dedup_key",
    ),
    CheckConstraint(
        "channel IN ('push', 'smtp', 'webhook', 'mqtt')",
        name="notification_delivery_task_channel_check",
    ),
    CheckConstraint(
        "state IN ('pending', 'retry_wait', 'leased', 'sent', 'failed', 'unknown')",
        name="notification_delivery_task_state_check",
    ),
    CheckConstraint(
        "attempt_count >= 0", name="notification_delivery_task_attempt_count_check"
    ),
    CheckConstraint(
        "max_attempts >= 1", name="notification_delivery_task_max_attempts_check"
    ),
    CheckConstraint(
        "lease_epoch >= 0", name="notification_delivery_task_lease_epoch_check"
    ),
    CheckConstraint(
        "(state = 'leased') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
        name="notification_delivery_task_lease_check",
    ),
    CheckConstraint(
        "state <> 'retry_wait' OR next_attempt_at IS NOT NULL",
        name="notification_delivery_task_next_attempt_check",
    ),
    CheckConstraint(
        "(state = 'sent') = (sent_at IS NOT NULL)",
        name="notification_delivery_task_sent_at_check",
    ),
)

Index(
    "notification_delivery_task_due",
    notification_delivery_task.c.next_attempt_at,
    notification_delivery_task.c.created_at,
    notification_delivery_task.c.id,
    postgresql_where=text("state IN ('pending', 'retry_wait')"),
)
Index(
    "notification_delivery_task_expired_lease",
    notification_delivery_task.c.lease_until,
    postgresql_where=text("state = 'leased'"),
)

notification_audit = Table(
    "notification_audit",
    metadata,
    Column("event_id", _uuid(), primary_key=True),
    Column("owner_id", _uuid(), ForeignKey("owner.id"), nullable=False),
    Column("action", Text, nullable=False),
    Column(
        "occurred_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Column("record", JSONB, nullable=False),
    CheckConstraint(
        "record ? 'schema_version' AND record->>'schema_version' = '1'",
        name="notification_audit_record_check",
    ),
)

Index(
    "notification_audit_owner_time",
    notification_audit.c.owner_id,
    notification_audit.c.occurred_at.desc(),
)
