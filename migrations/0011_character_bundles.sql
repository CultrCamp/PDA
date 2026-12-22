BEGIN;

-- Compatibility expansion only: legacy personas/conversations remain unmapped.
DROP INDEX persona_singleton;
ALTER TABLE provider ADD CONSTRAINT provider_id_owner_unique UNIQUE (id, owner_id);
CREATE TABLE character_bundle (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    persona_id uuid NOT NULL UNIQUE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 128),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    model_id text NOT NULL CHECK (model_id IN ('hanaka-haru', 'iruka')),
    rig_path text NOT NULL CHECK (rig_path ~ '^/models/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.json$'),
    provider_id uuid,
    voice text CHECK (length(voice) BETWEEN 1 AND 128),
    CHECK (voice IS NULL OR provider_id IS NOT NULL),
    UNIQUE (id, persona_id),
    FOREIGN KEY (persona_id, owner_id) REFERENCES persona(id, owner_id),
    FOREIGN KEY (provider_id, owner_id) REFERENCES provider(id, owner_id)
);
-- All three logical components are mandatory columns of a single aggregate;
-- a persona cannot be attached to a second character.
ALTER TABLE conversation ADD COLUMN character_id uuid;
ALTER TABLE conversation ADD CONSTRAINT conversation_character_persona_fk
    FOREIGN KEY (character_id, persona_id) REFERENCES character_bundle(id, persona_id);

INSERT INTO schema_version(version) VALUES (11);
COMMIT;
