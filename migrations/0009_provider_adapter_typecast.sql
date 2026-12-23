BEGIN;

-- Forward repair for databases that already recorded schema version 8 before
-- the TypeCast adapter constraint was consolidated into 0002_providers.sql.
ALTER TABLE provider
    DROP CONSTRAINT IF EXISTS provider_adapter_type_check;

ALTER TABLE provider
    ADD CONSTRAINT provider_adapter_type_check
        CHECK (adapter_type IN ('openai_compatible', 'typecast'));

INSERT INTO schema_version (version) VALUES (9);

COMMIT;
