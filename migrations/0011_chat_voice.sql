BEGIN;

-- Allow a separate durable TTS text stream for the JSONC chat envelope.
DO $$
DECLARE constraint_name text;
BEGIN
    FOR constraint_name IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'chat_outbox'::regclass AND contype = 'c'
    LOOP
        EXECUTE format('ALTER TABLE chat_outbox DROP CONSTRAINT %I', constraint_name);
    END LOOP;
END $$;

ALTER TABLE chat_outbox
    ADD CONSTRAINT chat_outbox_type_check CHECK (type IN (
        'chat.queued', 'chat.started', 'chat.delta', 'chat.voice',
        'chat.completed', 'chat.failed', 'chat.cancelled'
    )),
    ADD CONSTRAINT chat_outbox_content_check CHECK (
        (type IN ('chat.delta', 'chat.voice')) = (content_cipher IS NOT NULL)
    ),
    ADD CONSTRAINT chat_outbox_key_check CHECK (
        (content_cipher IS NULL) = (key_version IS NULL)
    ),
    ADD CONSTRAINT chat_outbox_error_check CHECK (
        (type = 'chat.failed') = (error_code IS NOT NULL)
    ),
    ADD CONSTRAINT chat_outbox_schema_version_check CHECK (schema_version = 1);

INSERT INTO schema_version (version) VALUES (11);

COMMIT;
