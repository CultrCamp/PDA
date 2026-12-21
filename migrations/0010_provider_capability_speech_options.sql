BEGIN;

-- Move speech options from provider-level to capability-level because each
-- capability has one selected model binding. Rows keep an entry only when the
-- capability is enabled and has a configured model. STT keeps language (null
-- means auto-detect); TTS keeps style and only carries voice when it was set.
-- This migration is one-way: it drops provider.speech_options, so downgrading
-- requires a separate restore migration (matching the repository's forward-only
-- migration convention).
ALTER TABLE provider
    ADD COLUMN capability_speech_options jsonb NOT NULL
    DEFAULT '{"schema_version":1,"stt":null,"tts":null}'::jsonb
    CONSTRAINT provider_capability_speech_options_check
    CHECK (
        jsonb_typeof(capability_speech_options) = 'object'
        AND capability_speech_options ? 'schema_version'
        AND capability_speech_options->>'schema_version' = '1'
    );

UPDATE provider
   SET capability_speech_options = jsonb_build_object(
       'schema_version', 1,
       'stt', CASE
           WHEN 'stt' = ANY(capabilities)
            AND NULLIF(btrim(COALESCE(capability_models->'models'->>'stt', '')), '') IS NOT NULL
           THEN jsonb_build_object('language', speech_options->'language')
           ELSE NULL
       END,
       'tts', CASE
           WHEN 'tts' = ANY(capabilities)
            AND NULLIF(btrim(COALESCE(capability_models->'models'->>'tts', '')), '') IS NOT NULL
           THEN jsonb_build_object('style', speech_options->'style')
                || CASE
                    WHEN NULLIF(btrim(COALESCE(speech_options->>'voice', '')), '') IS NOT NULL
                    THEN jsonb_build_object('voice', speech_options->>'voice')
                    ELSE '{}'::jsonb
                END
           ELSE NULL
       END
   );

ALTER TABLE provider DROP COLUMN speech_options;

INSERT INTO schema_version (version) VALUES (10);
COMMIT;
