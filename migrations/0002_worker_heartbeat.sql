BEGIN;

CREATE TABLE worker_heartbeat (
    role text PRIMARY KEY CHECK (role = 'agent'),
    instance_id uuid NOT NULL,
    observed_at timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN ('ready', 'blocked')),
    schema_version integer NOT NULL DEFAULT 1 CHECK (schema_version = 1)
);

INSERT INTO schema_version (version) VALUES (2);

COMMIT;
