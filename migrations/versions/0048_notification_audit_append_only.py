"""0048_notification_audit_append_only.sql

Revision ID: f4c2b8e6a1d9
Revises: e3a7c9d1f4b6
Create Date: 2026-12-31

Issue #273: make the existing ``notification_audit`` table append-only for the
runtime database role by revoking UPDATE, DELETE and TRUNCATE from PUBLIC,
matching the ``auth_audit`` migration pattern. The table schema and existing
rows are unchanged.
"""

from __future__ import annotations

from alembic import op

revision = "f4c2b8e6a1d9"
down_revision = "e3a7c9d1f4b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON notification_audit FROM PUBLIC")


def downgrade() -> None:
    # Revoking write privileges is a non-destructive append-only hardening
    # step; rolling it back is intentionally a no-op so a downgrade never
    # re-grants UPDATE/DELETE/TRUNCATE on the audit trail.
    pass
