"""0046_auth_proof_jti.sql

Revision ID: 9f3b7c2e5a81
Revises: c4a9e2f7b1d6
Create Date: 2026-12-31

Issue #471: request-scoped Device Proof (JWS ES256) replay protection.
Stores only the SHA-256 hex digest of each ``jti`` with a short retention
window (default 300 seconds) so replay checks stay in PostgreSQL and never
depend on Redis. Expired rows are pruned in batches by the ``expires_at``
index.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "9f3b7c2e5a81"
down_revision = "c4a9e2f7b1d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_proof_jti",
        sa.Column("jti_hash", sa.Text(), primary_key=True),
        sa.Column(
            "device_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("device.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "expires_at > occurred_at",
            name="auth_proof_jti_expires_check",
        ),
    )
    op.create_index(
        "auth_proof_jti_expires_at",
        "auth_proof_jti",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("auth_proof_jti_expires_at", table_name="auth_proof_jti")
    op.drop_table("auth_proof_jti")
