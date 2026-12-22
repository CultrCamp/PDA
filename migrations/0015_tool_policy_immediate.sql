BEGIN;

-- ADR-017: tool calls no longer require an operator approval state.
-- New tool_call/tool_audit records use schema_version '2' while existing v1
-- records stay readable and idempotency-preserving. Forward-only: no table or
-- row is deleted and tool_audit stays append-only.

-- Drop only the schema_version CHECK constraints defined by 0007 (matched by
-- their exact state/record expression, not any constraint mentioning the word).
DO $$
DECLARE
    constraint record;
BEGIN
    FOR constraint IN
        SELECT c.conname
        FROM pg_constraint c
        WHERE c.conrelid = 'tool_call'::regclass
          AND c.contype = 'c'
          AND pg_get_constraintdef(c.oid)
              LIKE '%state->>''schema_version''%'
    LOOP
        EXECUTE format(
            'ALTER TABLE tool_call DROP CONSTRAINT %I',
            constraint.conname
        );
    END LOOP;
END
$$;
ALTER TABLE tool_call
    ADD CONSTRAINT tool_call_schema_version_check
        CHECK (
            state ? 'schema_version'
            AND state->>'schema_version' IN ('1', '2')
        );

DO $$
DECLARE
    constraint record;
BEGIN
    FOR constraint IN
        SELECT c.conname
        FROM pg_constraint c
        WHERE c.conrelid = 'tool_audit'::regclass
          AND c.contype = 'c'
          AND pg_get_constraintdef(c.oid)
              LIKE '%record->>''schema_version''%'
    LOOP
        EXECUTE format(
            'ALTER TABLE tool_audit DROP CONSTRAINT %I',
            constraint.conname
        );
    END LOOP;
END
$$;
ALTER TABLE tool_audit
    ADD CONSTRAINT tool_audit_schema_version_check
        CHECK (record->>'schema_version' IN ('1', '2'));

REVOKE UPDATE, DELETE, TRUNCATE ON tool_audit FROM PUBLIC;

INSERT INTO schema_version(version) VALUES (15);

COMMIT;
