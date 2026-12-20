BEGIN;

-- Remove non-AI kinds (search/weather belong to MCP integrations; notifications belong to server env).
DELETE FROM provider
 WHERE kind NOT IN ('llm', 'stt', 'tts', 'embedding', 'vision');

ALTER TABLE provider
    DROP CONSTRAINT IF EXISTS provider_kind_check,
    DROP CONSTRAINT IF EXISTS provider_adapter_type_check,
    DROP CONSTRAINT IF EXISTS provider_owner_id_kind_provider_key_key;

DROP INDEX IF EXISTS provider_default_per_kind;
DROP INDEX IF EXISTS provider_llm_key_scope_unique;

ALTER TABLE provider
    ADD COLUMN capabilities text[] NOT NULL DEFAULT ARRAY['llm']::text[],
    ADD COLUMN capability_models jsonb NOT NULL DEFAULT '{"schema_version": 1, "models": {}}'::jsonb;

UPDATE provider
   SET capabilities = ARRAY[kind],
       adapter_type = 'openai_compatible',
       capability_models = jsonb_build_object(
           'schema_version', 1,
           'models',
           CASE
               WHEN model_or_voice IS NOT NULL AND length(trim(model_or_voice)) > 0
                   THEN jsonb_build_object(kind, model_or_voice)
               ELSE '{}'::jsonb
           END
       );

ALTER TABLE provider
    ADD CONSTRAINT provider_kind_check
        CHECK (kind IN ('llm', 'stt', 'tts', 'embedding', 'vision')),
    ADD CONSTRAINT provider_adapter_type_check
        CHECK (adapter_type IN ('openai_compatible')),
    ADD CONSTRAINT provider_capabilities_check
        CHECK (
            cardinality(capabilities) >= 1
            AND capabilities <@ ARRAY['llm', 'stt', 'tts', 'embedding', 'vision']::text[]
        ),
    ADD CONSTRAINT provider_capability_models_check
        CHECK (
            capability_models ? 'schema_version'
            AND capability_models->>'schema_version' = '1'
            AND jsonb_typeof(capability_models->'models') = 'object'
        ),
    ADD CONSTRAINT provider_owner_key_unique UNIQUE (owner_id, provider_key);

CREATE UNIQUE INDEX provider_llm_key_scope_unique
    ON provider (owner_id, key_scope_hash)
    WHERE 'llm' = ANY(capabilities) AND key_scope_hash IS NOT NULL;

CREATE UNIQUE INDEX provider_default_llm_unique
    ON provider (owner_id)
    WHERE 'llm' = ANY(capabilities) AND is_default;

INSERT INTO schema_version (version) VALUES (7);

COMMIT;
