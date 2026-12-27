"""0035_context_capture_limits.sql

Revision ID: d4a1e7c9b2f3
Revises: e2c7a9d4f1b8
Create Date: 2026-12-27

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4a1e7c9b2f3"
down_revision = "e2c7a9d4f1b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # issue #200: size limits, truncation metadata, and explicit records for
    # steps that could not be captured.
    op.add_column(
        "context_capture",
        sa.Column(
            "capture_status",
            sa.Text,
            nullable=False,
            server_default=sa.text("'captured'"),
        ),
    )
    op.add_column(
        "context_capture",
        sa.Column("missing_reason", sa.Text, nullable=True),
    )
    op.add_column(
        "context_capture",
        sa.Column(
            "truncated",
            sa.Boolean,
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "context_capture",
        sa.Column("truncation_reason", sa.Text, nullable=True),
    )
    op.add_column(
        "context_capture",
        sa.Column(
            "stored_bytes",
            sa.Integer,
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.alter_column("context_capture", "components_cipher", nullable=True)
    op.alter_column("context_capture", "key_version", nullable=True)

    op.execute(
        sa.text(
            "UPDATE context_capture SET stored_bytes = octet_length(components_cipher) "
            "WHERE capture_status = 'captured' AND components_cipher IS NOT NULL"
        )
    )

    op.drop_constraint(
        "context_capture_key_version_check",
        "context_capture",
        type_="check",
    )
    op.create_check_constraint(
        "context_capture_key_version_check",
        "context_capture",
        "key_version IS NULL OR key_version > 0",
    )
    op.create_check_constraint(
        "context_capture_capture_status_check",
        "context_capture",
        "capture_status IN ('captured', 'missing')",
    )
    op.create_check_constraint(
        "context_capture_missing_reason_check",
        "context_capture",
        "(capture_status = 'missing' AND missing_reason IS NOT NULL AND "
        "missing_reason IN ('write_failed', 'store_unavailable')) OR "
        "(capture_status = 'captured' AND missing_reason IS NULL)",
    )
    op.create_check_constraint(
        "context_capture_truncation_check",
        "context_capture",
        "(truncated = false AND truncation_reason IS NULL) OR "
        "(truncated = true AND truncation_reason IS NOT NULL AND "
        "truncation_reason = 'step_size_limit')",
    )
    op.create_check_constraint(
        "context_capture_stored_bytes_check",
        "context_capture",
        "stored_bytes >= 0",
    )
    op.create_check_constraint(
        "context_capture_payload_check",
        "context_capture",
        "deleted_at IS NOT NULL OR "
        "(capture_status = 'captured' AND components_cipher IS NOT NULL AND "
        "key_version IS NOT NULL AND key_version > 0 AND stored_bytes > 0) OR "
        "(capture_status = 'missing' AND components_cipher IS NULL AND "
        "key_version IS NULL AND stored_bytes = 0 AND truncated = false AND "
        "truncation_reason IS NULL)",
    )
    op.create_index(
        "context_capture_owner_active_started",
        "context_capture",
        ["owner_id", "started_at", "id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM context_capture WHERE capture_status = 'missing'"))
    op.drop_index(
        "context_capture_owner_active_started",
        table_name="context_capture",
    )
    op.drop_constraint(
        "context_capture_payload_check",
        "context_capture",
        type_="check",
    )
    op.drop_constraint(
        "context_capture_stored_bytes_check",
        "context_capture",
        type_="check",
    )
    op.drop_constraint(
        "context_capture_truncation_check",
        "context_capture",
        type_="check",
    )
    op.drop_constraint(
        "context_capture_missing_reason_check",
        "context_capture",
        type_="check",
    )
    op.drop_constraint(
        "context_capture_capture_status_check",
        "context_capture",
        type_="check",
    )
    op.drop_constraint(
        "context_capture_key_version_check",
        "context_capture",
        type_="check",
    )
    op.drop_column("context_capture", "stored_bytes")
    op.drop_column("context_capture", "truncation_reason")
    op.drop_column("context_capture", "truncated")
    op.drop_column("context_capture", "missing_reason")
    op.drop_column("context_capture", "capture_status")
    op.alter_column("context_capture", "key_version", nullable=False)
    op.alter_column("context_capture", "components_cipher", nullable=False)
    op.create_check_constraint(
        "context_capture_key_version_check",
        "context_capture",
        "key_version > 0",
    )
