BEGIN;

ALTER TABLE provider
    DROP CONSTRAINT IF EXISTS provider_adapter_type_check;

ALTER TABLE provider
    ADD CONSTRAINT provider_adapter_type_check
        CHECK (adapter_type IN ('openai_compatible', 'typecast'));

INSERT INTO schema_version (version) VALUES (14);

COMMIT;
