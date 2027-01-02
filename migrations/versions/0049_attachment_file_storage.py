"""0049_attachment_file_storage.sql

Revision ID: b6e2f4a8c1d3
Revises: f4c2b8e6a1d9
Create Date: 2027-01-02

Issue #423: store attachment originals in the configured FileStorageProvider
(ADR-041). ``attachment_blob`` becomes a pointer/state table: legacy rows keep
their ``content_cipher`` and are treated as ``stored`` while new rows point at
an encrypted object in the provider. ``key_version`` stays required.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b6e2f4a8c1d3"
down_revision = "f4c2b8e6a1d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "attachment_blob",
        sa.Column("storage_adapter", sa.Text(), nullable=True),
    )
    op.add_column(
        "attachment_blob",
        sa.Column("storage_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "attachment_blob",
        sa.Column("storage_fingerprint", sa.Text(), nullable=True),
    )
    op.add_column(
        "attachment_blob",
        sa.Column(
            "storage_state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'stored'"),
        ),
    )
    op.alter_column(
        "attachment_blob",
        "content_cipher",
        existing_type=postgresql.BYTEA(),
        nullable=True,
    )
    op.create_check_constraint(
        "attachment_blob_storage_pair",
        "attachment_blob",
        "(storage_adapter IS NULL) = (storage_key IS NULL) "
        "AND (storage_adapter IS NULL) = (storage_fingerprint IS NULL)",
    )
    op.create_check_constraint(
        "attachment_blob_storage_source",
        "attachment_blob",
        "content_cipher IS NOT NULL OR storage_adapter IS NOT NULL",
    )
    op.create_check_constraint(
        "attachment_blob_storage_state_check",
        "attachment_blob",
        "storage_state IN ('pending', 'stored', 'pending_delete')",
    )
    op.create_check_constraint(
        "attachment_blob_storage_required",
        "attachment_blob",
        "storage_state = 'stored' OR "
        "(storage_adapter IS NOT NULL AND storage_key IS NOT NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    result = bind.execute(
        sa.text(
            "SELECT EXISTS ("
            "SELECT 1 FROM attachment_blob WHERE content_cipher IS NULL"
            ")"
        )
    )
    try:
        file_only = result.scalar()
    finally:
        result.close()
        # asyncpg leaves the unnamed portal open until the transaction ends;
        # close it before any ALTER TABLE on the same connection.
        bind.execute(sa.text("CLOSE ALL"))
    if file_only:
        raise RuntimeError(
            "Attachment storage downgrade requires reverse-copied attachment blobs"
        )
    op.drop_constraint(
        "attachment_blob_storage_required", "attachment_blob", type_="check"
    )
    op.drop_constraint(
        "attachment_blob_storage_state_check", "attachment_blob", type_="check"
    )
    op.drop_constraint(
        "attachment_blob_storage_source", "attachment_blob", type_="check"
    )
    op.drop_constraint("attachment_blob_storage_pair", "attachment_blob", type_="check")
    op.alter_column(
        "attachment_blob",
        "content_cipher",
        existing_type=postgresql.BYTEA(),
        nullable=False,
    )
    op.drop_column("attachment_blob", "storage_state")
    op.drop_column("attachment_blob", "storage_fingerprint")
    op.drop_column("attachment_blob", "storage_key")
    op.drop_column("attachment_blob", "storage_adapter")
