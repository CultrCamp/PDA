"""0027_chat_attachments.sql

Revision ID: c3f8a1d6e4b7
Revises: a9c4e7f2b6d1
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c3f8a1d6e4b7"
down_revision = "a9c4e7f2b6d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-17 / issue #33: encrypted attachment originals and message attachment metadata.
    op.create_table(
        "attachment_blob",
        sa.Column("ref", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("content_cipher", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], name="attachment_blob_owner_id_fkey"
        ),
    )
    op.create_table(
        "message_attachment",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("ref", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("filename_cipher", sa.LargeBinary, nullable=True),
        sa.Column("filename_key_version", sa.Integer, nullable=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("mime", sa.Text, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("content_hash", sa.Text, nullable=False),
        sa.Column("consent", sa.Boolean, nullable=False),
        sa.Column(
            "persistence", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "status", sa.Text, nullable=False, server_default=sa.text("'uploaded'")
        ),
        sa.Column("derived_cipher", sa.LargeBinary, nullable=True),
        sa.Column("derived_key_version", sa.Integer, nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], name="message_attachment_owner_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversation.id"],
            name="message_attachment_conversation_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["message.id"],
            name="message_attachment_message_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ref"],
            ["attachment_blob.ref"],
            name="message_attachment_ref_fkey",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("ref", name="message_attachment_ref_key"),
        sa.CheckConstraint(
            "kind IN ('image', 'pdf', 'text', 'office')",
            name="message_attachment_kind_check",
        ),
        sa.CheckConstraint(
            "status IN ('uploaded', 'attached', 'expired', 'deleted')",
            name="message_attachment_status_check",
        ),
        sa.CheckConstraint("size >= 0", name="message_attachment_size_check"),
        sa.CheckConstraint("consent", name="message_attachment_consent_check"),
        sa.CheckConstraint(
            "(filename_cipher IS NULL) = (filename_key_version IS NULL)",
            name="message_attachment_filename_pair",
        ),
        sa.CheckConstraint(
            "(derived_cipher IS NULL) = (derived_key_version IS NULL)",
            name="message_attachment_derived_pair",
        ),
        sa.CheckConstraint(
            "(status IN ('expired', 'deleted')) = (deleted_at IS NOT NULL)",
            name="message_attachment_deleted_state",
        ),
        sa.CheckConstraint(
            "(status IN ('expired', 'deleted')) = (ref IS NULL)",
            name="message_attachment_ref_state",
        ),
        sa.CheckConstraint(
            "status <> 'attached' OR message_id IS NOT NULL",
            name="message_attachment_attached_message_check",
        ),
        sa.CheckConstraint(
            "status <> 'uploaded' OR message_id IS NULL",
            name="message_attachment_uploaded_message_check",
        ),
    )
    op.create_index("message_attachment_message", "message_attachment", ["message_id"])
    op.create_index(
        "message_attachment_conversation", "message_attachment", ["conversation_id"]
    )
    op.create_index(
        "message_attachment_pending",
        "message_attachment",
        ["owner_id", "expires_at"],
        postgresql_where=sa.text("message_id IS NULL AND status = 'uploaded'"),
    )


def downgrade() -> None:
    op.drop_index("message_attachment_pending", table_name="message_attachment")
    op.drop_index("message_attachment_conversation", table_name="message_attachment")
    op.drop_index("message_attachment_message", table_name="message_attachment")
    op.drop_table("message_attachment")
    op.drop_table("attachment_blob")
