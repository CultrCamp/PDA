BEGIN;

-- Voice IDs may use the same 200-character bound as provider speech options.
ALTER TABLE character_bundle
    DROP CONSTRAINT IF EXISTS character_bundle_voice_check;
ALTER TABLE character_bundle
    ADD CONSTRAINT character_bundle_voice_check
        CHECK (voice IS NULL OR length(voice) BETWEEN 1 AND 200);

ALTER TABLE character_bundle
    ADD COLUMN IF NOT EXISTS voice_style text;
ALTER TABLE character_bundle
    DROP CONSTRAINT IF EXISTS character_bundle_voice_style_check;
ALTER TABLE character_bundle
    ADD CONSTRAINT character_bundle_voice_style_check
        CHECK (voice_style IS NULL OR length(voice_style) BETWEEN 1 AND 200);
ALTER TABLE character_bundle
    DROP CONSTRAINT IF EXISTS character_bundle_voice_source_check;
ALTER TABLE character_bundle
    ADD CONSTRAINT character_bundle_voice_source_check
        CHECK (
            (voice IS NULL AND voice_style IS NULL)
            OR provider_id IS NOT NULL
        );

-- TTS voice/style are character-owned. Preserve legacy provider selections on
-- each character that referenced the provider before removing them from provider.
UPDATE character_bundle c
SET voice = COALESCE(
        c.voice,
        NULLIF(p.capability_speech_options->'tts'->>'voice', '')
    ),
    voice_style = COALESCE(
        c.voice_style,
        NULLIF(p.capability_speech_options->'tts'->>'style', '')
    )
FROM provider p
WHERE c.provider_id = p.id
  AND jsonb_typeof(p.capability_speech_options->'tts') = 'object';

UPDATE provider
SET capability_speech_options = jsonb_build_object(
    'schema_version', 1,
    'stt', capability_speech_options->'stt'
)
WHERE capability_speech_options ? 'tts';

INSERT INTO schema_version (version) VALUES (10);

COMMIT;
