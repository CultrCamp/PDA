"""0011_chat_voice.sql

Revision ID: 7958c19dd168
Revises: 652ce4a34efb
Create Date: 2026-12-24

"""

from __future__ import annotations

from alembic import op

revision = "7958c19dd168"
down_revision = "652ce4a34efb"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Allow a separate durable TTS text stream for the JSONC chat envelope.
    op.execute(
        """
        DO $$
        DECLARE constraint_name text;
        BEGIN
            FOR constraint_name IN
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'chat_outbox'::regclass AND contype = 'c'
            LOOP
                EXECUTE format('ALTER TABLE chat_outbox DROP CONSTRAINT %I', constraint_name);
            END LOOP;
        END $$
        """
    )
    op.execute(
        """
        ALTER TABLE chat_outbox
            ADD CONSTRAINT chat_outbox_type_check CHECK (type IN (
                'chat.queued', 'chat.started', 'chat.delta', 'chat.voice',
                'chat.completed', 'chat.failed', 'chat.cancelled'
            )),
            ADD CONSTRAINT chat_outbox_content_check CHECK (
                (type IN ('chat.delta', 'chat.voice')) = (content_cipher IS NOT NULL)
            ),
            ADD CONSTRAINT chat_outbox_key_check CHECK (
                (content_cipher IS NULL) = (key_version IS NULL)
            ),
            ADD CONSTRAINT chat_outbox_error_check CHECK (
                (type = 'chat.failed') = (error_code IS NOT NULL)
            ),
            ADD CONSTRAINT chat_outbox_schema_version_check CHECK (schema_version = 1)
        """
    )


def downgrade() -> None:
    pass
