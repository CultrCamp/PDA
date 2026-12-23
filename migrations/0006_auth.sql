BEGIN;

-- Schema-validated single-owner aggregate. Row lock serializes setup,
-- challenge consumption, recovery and revocation across API workers.
CREATE TABLE auth_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    state jsonb NOT NULL CHECK(state->>'schema_version' = '1')
);
INSERT INTO auth_state(state) VALUES('{"schema_version":1}');

CREATE TABLE auth_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event text NOT NULL,
    outcome text NOT NULL CHECK(outcome IN ('ok','denied')),
    trace_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL,
    actor_id uuid,
    session_id uuid,
    target_id varchar(128),
    status_code integer CHECK(status_code BETWEEN 100 AND 599),
    error_code varchar(64)
);
REVOKE UPDATE, DELETE, TRUNCATE ON auth_audit FROM PUBLIC;
INSERT INTO schema_version(version) VALUES(6);
COMMIT;
