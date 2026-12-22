BEGIN;

-- Owner-scoped admission keys prevent duplicated personas after a lost response.
-- Existing characters are left intact; never invent historical request keys.
CREATE TABLE character_registration (
    owner_id uuid NOT NULL REFERENCES owner(id),
    idempotency_key uuid NOT NULL,
    character_id uuid NOT NULL REFERENCES character_bundle(id),
    request_hash bytea NOT NULL,
    PRIMARY KEY (owner_id, idempotency_key)
);
INSERT INTO schema_version(version) VALUES (12);
COMMIT;
