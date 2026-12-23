BEGIN;
CREATE TABLE tool_call (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    idempotency_key uuid NOT NULL,
    state jsonb NOT NULL CHECK(state ? 'schema_version' AND state->>'schema_version' = '1'),
    UNIQUE(owner_id,idempotency_key),
    CHECK((state->>'id')::uuid = id),
    CHECK((state#>>'{principal,owner_id}')::uuid = owner_id),
    CHECK((state->>'idempotency_key')::uuid = idempotency_key)
);
CREATE TABLE tool_audit (
    event_id uuid PRIMARY KEY,
    call_id uuid REFERENCES tool_call(id),
    owner_id uuid NOT NULL REFERENCES owner(id),
    event text NOT NULL,
    record jsonb NOT NULL CHECK(record->>'schema_version' = '1')
);
REVOKE UPDATE, DELETE, TRUNCATE ON tool_audit FROM PUBLIC;
INSERT INTO schema_version(version) VALUES(7);
COMMIT;
