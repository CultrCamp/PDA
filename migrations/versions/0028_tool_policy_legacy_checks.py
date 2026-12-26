"""0028_tool_policy_legacy_checks.sql

Revision ID: b7d2e9f4a1c3
Revises: c3f8a1d6e4b7
Create Date: 2026-12-26

"""

from __future__ import annotations

from alembic import op

revision = "b7d2e9f4a1c3"
down_revision = "c3f8a1d6e4b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADR-017: databases migrated with the pre-fix 0015 kept the v1-only CHECK
    # constraints because its pg_get_constraintdef LIKE pattern omitted the
    # spaces PostgreSQL renders around ->>. Drop those constraints so
    # schema_version '2' tool_call/tool_audit records can be stored. Fresh
    # databases already dropped them in 0015, so both statements are no-ops there.
    op.execute("ALTER TABLE tool_call DROP CONSTRAINT IF EXISTS tool_call_state_check")
    op.execute(
        "ALTER TABLE tool_audit DROP CONSTRAINT IF EXISTS tool_audit_record_check"
    )


def downgrade() -> None:
    pass
