BEGIN;
ALTER TABLE provider ADD COLUMN speech_options jsonb NOT NULL
    DEFAULT '{"schema_version":1,"voice":"alloy","language":"ko","style":null}'::jsonb
    CHECK (jsonb_typeof(speech_options) = 'object'
        AND speech_options ? 'schema_version'
        AND speech_options->>'schema_version' = '1');
INSERT INTO schema_version (version) VALUES (8);
COMMIT;
