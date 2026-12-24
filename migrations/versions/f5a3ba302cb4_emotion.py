"""0008_emotion.sql

Revision ID: f5a3ba302cb4
Revises: 24f991c5389c
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f5a3ba302cb4"
down_revision = "24f991c5389c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "emotion_state",
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("valence", sa.Float, nullable=False, server_default=sa.text("0")),
        sa.Column("arousal", sa.Float, nullable=False, server_default=sa.text("0.35")),
        sa.Column("dominance", sa.Float, nullable=False, server_default=sa.text("0.5")),
        sa.Column("energy", sa.Float, nullable=False, server_default=sa.text("0.5")),
        sa.Column("expression_hint", postgresql.JSONB, nullable=True),
        sa.Column(
            "last_event_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.CheckConstraint("valence >= -1 AND valence <= 1", name="emotion_state_valence_check"),
        sa.CheckConstraint("arousal >= 0 AND arousal <= 1", name="emotion_state_arousal_check"),
        sa.CheckConstraint(
            "dominance >= 0 AND dominance <= 1", name="emotion_state_dominance_check"
        ),
        sa.CheckConstraint("energy >= 0 AND energy <= 1", name="emotion_state_energy_check"),
        sa.CheckConstraint("version > 0", name="emotion_state_version_check"),
        sa.CheckConstraint(
            "expression_hint IS NULL OR jsonb_typeof(expression_hint) = 'object'",
            name="emotion_state_expression_hint_check",
        ),
    )
    op.create_table(
        "relationship_state",
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("affection", sa.Float, nullable=False, server_default=sa.text("0.4")),
        sa.Column("familiarity", sa.Float, nullable=False, server_default=sa.text("0.25")),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "window_affection_delta", sa.Float, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "window_familiarity_delta", sa.Float, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.CheckConstraint(
            "affection >= 0 AND affection <= 1", name="relationship_state_affection_check"
        ),
        sa.CheckConstraint(
            "familiarity >= 0 AND familiarity <= 1",
            name="relationship_state_familiarity_check",
        ),
        sa.CheckConstraint("version > 0", name="relationship_state_version_check"),
    )
    op.create_table(
        "emotion_event",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("context_ref", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("validated_delta", postgresql.JSONB, nullable=False),
        sa.Column("expression", postgresql.JSONB, nullable=True),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("owner_epoch", sa.BigInteger, nullable=False),
        sa.CheckConstraint(
            "source IN ('emotion_role', 'neutral_calibration')",
            name="emotion_event_source_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(validated_delta) = 'object'",
            name="emotion_event_validated_delta_check",
        ),
        sa.CheckConstraint(
            "expression IS NULL OR jsonb_typeof(expression) = 'object'",
            name="emotion_event_expression_check",
        ),
        sa.CheckConstraint("length(reason) <= 200", name="emotion_event_reason_check"),
        sa.CheckConstraint("owner_epoch > 0", name="emotion_event_owner_epoch_check"),
    )
    op.create_index(
        "emotion_event_persona_occurred",
        "emotion_event",
        ["persona_id", sa.text("occurred_at DESC"), sa.text("event_id DESC")],
    )
    op.create_table(
        "emotion_engine_owner",
        sa.Column("singleton", sa.Boolean, primary_key=True, server_default=sa.text("true")),
        sa.Column("instance_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_epoch", sa.BigInteger, nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("singleton", name="emotion_engine_owner_singleton_check"),
        sa.CheckConstraint("owner_epoch > 0", name="emotion_engine_owner_owner_epoch_check"),
    )
    op.create_table(
        "settings",
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("value", postgresql.JSONB, nullable=False),
        sa.Column(
            "schema_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("scope", "key"),
        sa.CheckConstraint("schema_version = 1", name="settings_schema_version_check"),
        sa.CheckConstraint("version > 0", name="settings_version_check"),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_table("emotion_engine_owner")
    op.drop_table("emotion_event")
    op.drop_table("relationship_state")
    op.drop_table("emotion_state")
