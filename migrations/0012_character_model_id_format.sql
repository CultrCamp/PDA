BEGIN;

-- Live2D model catalog is owned by the web client/assets. Persist a safe
-- opaque model identifier instead of duplicating the catalog as a DB allowlist.
ALTER TABLE character_bundle
    DROP CONSTRAINT IF EXISTS character_bundle_model_id_check;
ALTER TABLE character_bundle
    ADD CONSTRAINT character_bundle_model_id_check
        CHECK (model_id ~ '^[a-z0-9][a-z0-9-]{0,63}$');

INSERT INTO schema_version (version) VALUES (12);

COMMIT;
