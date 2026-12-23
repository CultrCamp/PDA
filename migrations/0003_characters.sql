BEGIN;

CREATE TABLE persona (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    name text NOT NULL,
    core_version integer NOT NULL CHECK (core_version > 0),
    UNIQUE (id, owner_id)
);

CREATE TABLE persona_traits (
    persona_id uuid PRIMARY KEY REFERENCES persona(id),
    tone text NOT NULL,
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    base_system_prompt_cipher bytea,
    base_system_prompt_key_version integer,
    CONSTRAINT persona_base_prompt_envelope CHECK (
        (base_system_prompt_cipher IS NULL AND base_system_prompt_key_version IS NULL)
        OR (
            base_system_prompt_cipher IS NOT NULL
            AND base_system_prompt_key_version IS NOT NULL
            AND base_system_prompt_key_version > 0
        )
    )
);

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

-- Owner-scoped admission keys prevent duplicated personas after a lost response.
CREATE TABLE character_registration (
    owner_id uuid NOT NULL REFERENCES owner(id),
    idempotency_key uuid NOT NULL,
    character_id uuid NOT NULL REFERENCES character_bundle(id),
    request_hash bytea NOT NULL,
    PRIMARY KEY (owner_id, idempotency_key)
);

INSERT INTO schema_version (version) VALUES (3);

COMMIT;
