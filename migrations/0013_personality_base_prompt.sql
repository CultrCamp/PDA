BEGIN;

-- Preserve legacy personalities without inventing a character background.
ALTER TABLE persona_traits
    ADD COLUMN base_system_prompt_cipher bytea,
    ADD COLUMN base_system_prompt_key_version integer,
    ADD CONSTRAINT persona_base_prompt_envelope CHECK (
        (base_system_prompt_cipher IS NULL AND base_system_prompt_key_version IS NULL)
        OR (base_system_prompt_cipher IS NOT NULL AND base_system_prompt_key_version IS NOT NULL AND base_system_prompt_key_version > 0)
    );
INSERT INTO schema_version(version) VALUES (13);
COMMIT;
