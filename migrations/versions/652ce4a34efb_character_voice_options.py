"""0010_character_voice_options.sql

Revision ID: 652ce4a34efb
Revises: b4702dc78cba
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "652ce4a34efb"
down_revision = "b4702dc78cba"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Voice IDs may use the same 200-character bound as provider speech options.
    op.drop_constraint("character_bundle_voice_check", "character_bundle", type_="check")
    op.create_check_constraint(
        "character_bundle_voice_check",
        "character_bundle",
        "voice IS NULL OR length(voice) BETWEEN 1 AND 200",
    )
    op.add_column("character_bundle", sa.Column("voice_style", sa.Text, nullable=True))
    op.create_check_constraint(
        "character_bundle_voice_style_check",
        "character_bundle",
        "voice_style IS NULL OR length(voice_style) BETWEEN 1 AND 200",
    )
    op.create_check_constraint(
        "character_bundle_voice_source_check",
        "character_bundle",
        "(voice IS NULL AND voice_style IS NULL) OR provider_id IS NOT NULL",
    )
    # TTS voice/style are character-owned. Preserve legacy provider selections on
    # each character that referenced the provider before removing them from provider.
    op.execute(
        """
        UPDATE character_bundle c
        SET voice = COALESCE(
                c.voice,
                NULLIF(p.capability_speech_options->'tts'->>'voice', '')
            ),
            voice_style = COALESCE(
                c.voice_style,
                NULLIF(p.capability_speech_options->'tts'->>'style', '')
            )
        FROM provider p
        WHERE c.provider_id = p.id
          AND jsonb_typeof(p.capability_speech_options->'tts') = 'object'
        """
    )
    op.execute(
        """
        UPDATE provider
        SET capability_speech_options = jsonb_build_object(
            'schema_version', 1,
            'stt', capability_speech_options->'stt'
        )
        WHERE capability_speech_options ? 'tts'
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        "character_bundle_voice_source_check", "character_bundle", type_="check"
    )
    op.drop_constraint(
        "character_bundle_voice_style_check", "character_bundle", type_="check"
    )
    op.drop_column("character_bundle", "voice_style")
    op.drop_constraint("character_bundle_voice_check", "character_bundle", type_="check")
    op.create_check_constraint(
        "character_bundle_voice_check",
        "character_bundle",
        "voice IS NULL OR length(voice) BETWEEN 1 AND 128",
    )
