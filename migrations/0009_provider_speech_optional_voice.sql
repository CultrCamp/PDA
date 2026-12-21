BEGIN;
-- Migration 0008 defaulted speech_options.voice to "alloy" for every provider.
-- Dropping that key makes the backend omit the TTS "voice" parameter unless
-- the owner configures one explicitly. This also removes "alloy" from rows
-- where an owner intentionally selected that voice, so those owners must
-- re-select a voice after upgrading; the column default below has no voice.
UPDATE provider
   SET speech_options = speech_options - 'voice'
 WHERE speech_options->>'voice' = 'alloy';
ALTER TABLE provider ALTER COLUMN speech_options SET DEFAULT
    '{"schema_version":1,"language":"ko","style":null}'::jsonb;
INSERT INTO schema_version (version) VALUES (9);
COMMIT;
