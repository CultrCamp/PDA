"""0014_personality_history.sql

Revision ID: cf1a2ac2ba4f
Revises: aff48f212616
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "cf1a2ac2ba4f"
down_revision = "aff48f212616"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Mutable traits are versioned separately from the user-owned core/base.
    op.create_table(
        "personality_version",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("parent_version", sa.Integer, nullable=True),
        sa.Column(
            "tone_tags",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "tastes",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "habits",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "relationship_warmth", sa.Float, nullable=False, server_default=sa.text("0.5")
        ),
        sa.Column(
            "relationship_playfulness",
            sa.Float,
            nullable=False,
            server_default=sa.text("0.3"),
        ),
        sa.Column(
            "relationship_formality",
            sa.Float,
            nullable=False,
            server_default=sa.text("0.5"),
        ),
        sa.Column("editor", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("source_event_id", sa.UUID(as_uuid=True), nullable=True, unique=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "persona_id", "version", name="personality_version_persona_id_version_key"
        ),
        sa.CheckConstraint("version > 0", name="personality_version_version_check"),
        sa.CheckConstraint(
            "relationship_warmth >= 0 AND relationship_warmth <= 1",
            name="personality_version_relationship_warmth_check",
        ),
        sa.CheckConstraint(
            "relationship_playfulness >= 0 AND relationship_playfulness <= 1",
            name="personality_version_relationship_playfulness_check",
        ),
        sa.CheckConstraint(
            "relationship_formality >= 0 AND relationship_formality <= 1",
            name="personality_version_relationship_formality_check",
        ),
        sa.CheckConstraint(
            "editor IN ('user', 'experience', 'neutral_calibration')",
            name="personality_version_editor_check",
        ),
        sa.CheckConstraint("length(reason) <= 500", name="personality_version_reason_check"),
    )
    op.create_index(
        "personality_version_persona_created",
        "personality_version",
        ["persona_id", sa.text("version DESC")],
    )
    op.create_table(
        "personality_state",
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column(
            "tone_tags",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "tastes",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "habits",
            postgresql.ARRAY(sa.Text),
            nullable=False,
            server_default=sa.text("ARRAY[]::text[]"),
        ),
        sa.Column(
            "relationship_warmth", sa.Float, nullable=False, server_default=sa.text("0.5")
        ),
        sa.Column(
            "relationship_playfulness",
            sa.Float,
            nullable=False,
            server_default=sa.text("0.3"),
        ),
        sa.Column(
            "relationship_formality",
            sa.Float,
            nullable=False,
            server_default=sa.text("0.5"),
        ),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "window_warmth_delta", sa.Float, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "window_playfulness_delta", sa.Float, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "window_formality_delta", sa.Float, nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["persona_id", "version"],
            ["personality_version.persona_id", "personality_version.version"],
            name="personality_state_persona_id_version_fkey",
        ),
        sa.CheckConstraint("version > 0", name="personality_state_version_check"),
        sa.CheckConstraint(
            "relationship_warmth >= 0 AND relationship_warmth <= 1",
            name="personality_state_relationship_warmth_check",
        ),
        sa.CheckConstraint(
            "relationship_playfulness >= 0 AND relationship_playfulness <= 1",
            name="personality_state_relationship_playfulness_check",
        ),
        sa.CheckConstraint(
            "relationship_formality >= 0 AND relationship_formality <= 1",
            name="personality_state_relationship_formality_check",
        ),
    )
    # Backfill existing personas with an initial mutable-trait version.
    op.execute(
        """
        INSERT INTO personality_version (id, persona_id, version, parent_version, editor, reason)
        SELECT gen_random_uuid(), p.id, 1, NULL, 'user', 'initial'
        FROM persona p
        WHERE NOT EXISTS (
            SELECT 1 FROM personality_version v WHERE v.persona_id = p.id
        )
        """
    )
    op.execute(
        """
        INSERT INTO personality_state (persona_id, version)
        SELECT p.id, 1
        FROM persona p
        ON CONFLICT (persona_id) DO NOTHING
        """
    )
    # Preserve the user-owned Personality base versions that existed before this migration.
    op.create_table(
        "personality_base_version",
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("parent_version", sa.Integer, nullable=True),
        sa.Column("tone", sa.Text, nullable=False),
        sa.Column("system_prompt_cipher", sa.LargeBinary, nullable=True),
        sa.Column("system_prompt_key_version", sa.Integer, nullable=True),
        sa.Column("editor", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("persona_id", "version"),
        sa.CheckConstraint("version > 0", name="personality_base_version_version_check"),
        sa.CheckConstraint(
            "length(tone) BETWEEN 1 AND 500", name="personality_base_version_tone_check"
        ),
        sa.CheckConstraint(
            "editor IN ('initial', 'user', 'neutral_calibration')",
            name="personality_base_version_editor_check",
        ),
        sa.CheckConstraint(
            "length(reason) <= 500", name="personality_base_version_reason_check"
        ),
        sa.CheckConstraint(
            "(system_prompt_cipher IS NULL AND system_prompt_key_version IS NULL) "
            "OR (system_prompt_cipher IS NOT NULL AND system_prompt_key_version IS NOT NULL "
            "AND system_prompt_key_version > 0)",
            name="personality_base_prompt_envelope",
        ),
    )
    op.execute(
        """
        INSERT INTO personality_base_version (
            persona_id, version, parent_version, tone,
            system_prompt_cipher, system_prompt_key_version, editor, reason, created_at
        )
        SELECT persona_id, version, NULL, tone,
               base_system_prompt_cipher, base_system_prompt_key_version,
               CASE WHEN version = 1 THEN 'initial' ELSE 'user' END,
               CASE WHEN version = 1 THEN 'initial' ELSE 'migrated current base' END,
               now()
        FROM persona_traits
        """
    )
    op.create_table(
        "personality_calibration",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "character_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("character_bundle.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("request_hash", sa.LargeBinary, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("expected_version", sa.Integer, nullable=False),
        sa.Column("input_tone", sa.Text, nullable=False),
        sa.Column("input_system_prompt_cipher", sa.LargeBinary, nullable=True),
        sa.Column("input_system_prompt_key_version", sa.Integer, nullable=True),
        sa.Column("proposed_tone", sa.Text, nullable=True),
        sa.Column("proposed_system_prompt_cipher", sa.LargeBinary, nullable=True),
        sa.Column("proposed_system_prompt_key_version", sa.Integer, nullable=True),
        sa.Column("applied_character_version", sa.Integer, nullable=True),
        sa.Column("applied_base_version", sa.Integer, nullable=True),
        sa.Column("emotion_event_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("error_code", sa.Text, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="personality_calibration_owner_id_idempotency_key_key",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="personality_calibration_status_check",
        ),
        sa.CheckConstraint(
            "expected_version > 0", name="personality_calibration_expected_version_check"
        ),
        sa.CheckConstraint(
            "length(input_tone) BETWEEN 1 AND 500",
            name="personality_calibration_input_tone_check",
        ),
        sa.CheckConstraint(
            "(input_system_prompt_cipher IS NULL AND input_system_prompt_key_version IS NULL) "
            "OR (input_system_prompt_cipher IS NOT NULL AND input_system_prompt_key_version IS NOT NULL "
            "AND input_system_prompt_key_version > 0)",
            name="personality_calibration_check",
        ),
        sa.CheckConstraint(
            "(proposed_system_prompt_cipher IS NULL AND proposed_system_prompt_key_version IS NULL) "
            "OR (proposed_system_prompt_cipher IS NOT NULL AND proposed_system_prompt_key_version IS NOT NULL "
            "AND proposed_system_prompt_key_version > 0)",
            name="personality_calibration_check1",
        ),
    )
    op.create_index(
        "personality_calibration_character_created",
        "personality_calibration",
        ["owner_id", "character_id", sa.text("created_at DESC"), "id"],
    )


def downgrade() -> None:
    op.drop_table("personality_calibration")
    op.drop_table("personality_base_version")
    op.drop_table("personality_state")
    op.drop_table("personality_version")
