"""0050_character_voice_style_description.sql

Revision ID: a7c9e1f3b5d2
Revises: b6e2f4a8c1d3
Create Date: 2027-01-03

Issue #87: store the character's independent voice pack design description
separately from the conversational ``tone`` and the TTS provider ``style``.
Existing rows keep a NULL value and are not backfilled.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1f3b5d2"
down_revision = "b6e2f4a8c1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "character_bundle",
        sa.Column("voice_style_description", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "character_bundle_voice_style_description_check",
        "character_bundle",
        "voice_style_description IS NULL OR "
        "(voice_style_description = btrim(voice_style_description, E' \\t\\r\\n') "
        "AND length(voice_style_description) BETWEEN 1 AND 2000)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "character_bundle_voice_style_description_check",
        "character_bundle",
        type_="check",
    )
    op.drop_column("character_bundle", "voice_style_description")
