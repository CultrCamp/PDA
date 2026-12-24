"""0015_tool_policy_immediate.sql

Revision ID: 4c5f3710b6e0
Revises: cf1a2ac2ba4f
Create Date: 2026-12-24

"""

from __future__ import annotations

from alembic import op

revision = "4c5f3710b6e0"
down_revision = "cf1a2ac2ba4f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADR-017: tool calls no longer require an operator approval state.
    # New tool_call/tool_audit records use schema_version '2' while existing v1
    # records stay readable and idempotency-preserving. Forward-only: no table or
    # row is deleted and tool_audit stays append-only.

    # Drop only the schema_version CHECK constraints defined by 0007 (matched by
    # their exact state/record expression, not any constraint mentioning the word).
    op.execute(
        """
        DO $$
        DECLARE
            con_name record;
        BEGIN
            FOR con_name IN
                SELECT c.conname
                FROM pg_constraint c
                WHERE c.conrelid = 'tool_call'::regclass
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid)
                      LIKE '%state ->> ''schema_version''%'
            LOOP
                EXECUTE format(
                    'ALTER TABLE tool_call DROP CONSTRAINT %I',
                    con_name.conname
                );
            END LOOP;
        END
        $$;
        """
    )
    op.execute(
        """
        ALTER TABLE tool_call
            ADD CONSTRAINT tool_call_schema_version_check
                CHECK (
                    state ? 'schema_version'
                    AND state->>'schema_version' IN ('1', '2')
                )
        """
    )
    op.execute(
        """
        DO $$
        DECLARE
            con_name record;
        BEGIN
            FOR con_name IN
                SELECT c.conname
                FROM pg_constraint c
                WHERE c.conrelid = 'tool_audit'::regclass
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid)
                      LIKE '%record ->> ''schema_version''%'
            LOOP
                EXECUTE format(
                    'ALTER TABLE tool_audit DROP CONSTRAINT %I',
                    con_name.conname
                );
            END LOOP;
        END
        $$;
        """
    )
    op.execute(
        """
        ALTER TABLE tool_audit
            ADD CONSTRAINT tool_audit_schema_version_check
                CHECK (record->>'schema_version' IN ('1', '2'))
        """
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON tool_audit FROM PUBLIC")


def downgrade() -> None:
    pass
