"""0021_chat_parts_widgets.sql

Revision ID: b3f1c2d4e5a6
Revises: 9f2a1c4b7d10
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b3f1c2d4e5a6"
down_revision = "9f2a1c4b7d10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADR-015 / FR-06 / FR-13 / DATA_MODEL 2.5: versioned content parts, stored
    # rendered widget HTML, source template/guideline JSON and data.
    op.create_table(
        "message_part",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "message_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("message.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("part_type", sa.Text, nullable=False),
        sa.Column("text_or_ref_cipher", sa.LargeBinary, nullable=True),
        sa.Column("key_version", sa.Integer, nullable=True),
        sa.Column("rendered_html_cipher", sa.LargeBinary, nullable=True),
        sa.Column("source_spec_cipher", sa.LargeBinary, nullable=True),
        sa.Column("data_cipher", sa.LargeBinary, nullable=True),
        sa.Column("widget_version", sa.Integer, nullable=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("render_status", sa.Text, nullable=True),
        sa.UniqueConstraint(
            "message_id", "position", name="message_part_message_id_position_key"
        ),
        sa.CheckConstraint(
            "part_type IN ('text', 'widget')", name="message_part_type_check"
        ),
        sa.CheckConstraint("position >= 0", name="message_part_position_check"),
        sa.CheckConstraint(
            "(part_type = 'widget') = (render_status IS NOT NULL)",
            name="message_part_render_status_check",
        ),
    )
    op.create_table(
        "widget_instance",
        sa.Column(
            "message_part_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("message_part.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("widget_id", sa.Text, nullable=True),
        sa.Column("template_hash", sa.Text, nullable=False),
        sa.Column("render_mode", sa.Text, nullable=False),
        sa.Column(
            "placement", sa.Text, nullable=False, server_default=sa.text("'inline'")
        ),
        sa.Column("sanitized_html_cipher", sa.LargeBinary, nullable=False),
        sa.Column("source_cipher", sa.LargeBinary, nullable=True),
        sa.Column("data_cipher", sa.LargeBinary, nullable=True),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "render_mode IN ('template', 'guideline', 'generated')",
            name="widget_instance_render_mode_check",
        ),
        sa.CheckConstraint(
            "placement IN ('inline', 'screen')",
            name="widget_instance_placement_check",
        ),
    )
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
                'chat.part', 'chat.completed', 'chat.failed', 'chat.cancelled'
            )),
            ADD CONSTRAINT chat_outbox_content_check CHECK (
                (type IN ('chat.delta', 'chat.voice', 'chat.part')) =
                (content_cipher IS NOT NULL)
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
    op.drop_table("widget_instance")
    op.drop_table("message_part")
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
        END $$;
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
