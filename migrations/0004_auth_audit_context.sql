BEGIN;
ALTER TABLE auth_audit
    ADD COLUMN actor_id uuid,
    ADD COLUMN session_id uuid,
    ADD COLUMN target_id varchar(128),
    ADD COLUMN status_code integer CHECK(status_code BETWEEN 100 AND 599),
    ADD COLUMN error_code varchar(64);
-- Historical events remain unattributed; never invent missing metadata.
INSERT INTO schema_version(version) VALUES(4);
COMMIT;
