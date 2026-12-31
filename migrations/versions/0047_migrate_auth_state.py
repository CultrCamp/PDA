"""0047_migrate_auth_state.sql

Revision ID: e3a7c9d1f4b6
Revises: 9f3b7c2e5a81
Create Date: 2026-12-31

Issue #463: migrate the legacy ``auth_state`` JSONB aggregate into the
normalized authentication tables and drop ``auth_state`` in the same verified
transaction. The migration is idempotent for an already dropped table and
rollback is only possible by restoring the pre-migration PostgreSQL backup.
"""

from __future__ import annotations

from alembic import op

from pda_persistence.auth_migration import migrate_auth_state_to_normalized

revision = "e3a7c9d1f4b6"
down_revision = "9f3b7c2e5a81"
branch_labels = None
depends_on = None


def upgrade() -> None:
    migrate_auth_state_to_normalized(op.get_bind(), revision="0047")


def downgrade() -> None:
    raise RuntimeError(
        "Migration 0047 drops auth_state irreversibly; rollback requires restoring "
        "the pre-migration PostgreSQL backup."
    )
