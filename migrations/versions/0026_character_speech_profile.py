"""0026_character_speech_profile.sql

Revision ID: a9c4e7f2b6d1
Revises: f5c9d3e7a1b2
Create Date: 2026-12-25

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a9c4e7f2b6d1"
down_revision = "f5c9d3e7a1b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CSI-03 / issue #46: versioned model-independent character speech profile.
    op.create_table(
        "character_speech_profile",
        sa.Column("character_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "version",
            sa.Integer,
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("profile", JSONB, nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "owner_id"],
            ["character_bundle.id", "character_bundle.owner_id"],
            name="character_speech_profile_character_id_owner_id_fkey",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "version > 0", name="character_speech_profile_version_check"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(profile) = 'object' AND profile ? 'schema_version' "
            "AND profile->>'schema_version' = '1.0'",
            name="character_speech_profile_profile_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("character_speech_profile")
