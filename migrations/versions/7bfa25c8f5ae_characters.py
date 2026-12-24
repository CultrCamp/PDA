"""0003_characters.sql

Revision ID: 7bfa25c8f5ae
Revises: 82fb073bda77
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "7bfa25c8f5ae"
down_revision = "82fb073bda77"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "persona",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("core_version", sa.Integer, nullable=False),
        sa.UniqueConstraint("id", "owner_id", name="persona_id_owner_id_key"),
        sa.CheckConstraint("core_version > 0", name="persona_core_version_check"),
    )
    op.create_table(
        "persona_traits",
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id"),
            primary_key=True,
        ),
        sa.Column("tone", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("base_system_prompt_cipher", sa.LargeBinary, nullable=True),
        sa.Column("base_system_prompt_key_version", sa.Integer, nullable=True),
        sa.CheckConstraint("version > 0", name="persona_traits_version_check"),
        sa.CheckConstraint(
            "(base_system_prompt_cipher IS NULL AND base_system_prompt_key_version IS NULL) "
            "OR (base_system_prompt_cipher IS NOT NULL AND base_system_prompt_key_version IS NOT NULL "
            "AND base_system_prompt_key_version > 0)",
            name="persona_base_prompt_envelope",
        ),
    )
    op.create_table(
        "character_bundle",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "persona_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("persona.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("model_id", sa.Text, nullable=False),
        sa.Column("rig_path", sa.Text, nullable=False),
        sa.Column("provider_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("voice", sa.Text, nullable=True),
        sa.UniqueConstraint("id", "persona_id", name="character_bundle_id_persona_id_key"),
        sa.ForeignKeyConstraint(
            ["persona_id", "owner_id"],
            ["persona.id", "persona.owner_id"],
            name="character_bundle_persona_id_owner_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id", "owner_id"],
            ["provider.id", "provider.owner_id"],
            name="character_bundle_provider_id_owner_id_fkey",
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="character_bundle_name_check"),
        sa.CheckConstraint("version > 0", name="character_bundle_version_check"),
        sa.CheckConstraint(
            "model_id IN ('hanaka-haru', 'iruka')", name="character_bundle_model_id_check"
        ),
        sa.CheckConstraint(
            "rig_path ~ '^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\\.json$'",
            name="character_bundle_rig_path_check",
        ),
        sa.CheckConstraint(
            "voice IS NULL OR length(voice) BETWEEN 1 AND 128",
            name="character_bundle_voice_check",
        ),
        sa.CheckConstraint(
            "voice IS NULL OR provider_id IS NOT NULL", name="character_bundle_check"
        ),
    )
    op.create_table(
        "character_registration",
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "character_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("character_bundle.id"),
            nullable=False,
        ),
        sa.Column("request_hash", sa.LargeBinary, nullable=False),
        sa.PrimaryKeyConstraint("owner_id", "idempotency_key"),
    )


def downgrade() -> None:
    op.drop_table("character_registration")
    op.drop_table("character_bundle")
    op.drop_table("persona_traits")
    op.drop_table("persona")
