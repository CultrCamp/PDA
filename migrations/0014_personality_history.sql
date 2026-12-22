BEGIN;

-- Mutable traits are versioned separately from the user-owned core/base.
CREATE TABLE personality_version (
    id uuid PRIMARY KEY,
    persona_id uuid NOT NULL REFERENCES persona(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    parent_version integer,
    tone_tags text[] NOT NULL DEFAULT ARRAY[]::text[],
    tastes text[] NOT NULL DEFAULT ARRAY[]::text[],
    habits text[] NOT NULL DEFAULT ARRAY[]::text[],
    relationship_warmth double precision NOT NULL DEFAULT 0.5
        CHECK (relationship_warmth >= 0 AND relationship_warmth <= 1),
    relationship_playfulness double precision NOT NULL DEFAULT 0.3
        CHECK (relationship_playfulness >= 0 AND relationship_playfulness <= 1),
    relationship_formality double precision NOT NULL DEFAULT 0.5
        CHECK (relationship_formality >= 0 AND relationship_formality <= 1),
    editor text NOT NULL CHECK (editor IN ('user', 'experience', 'neutral_calibration')),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    source_event_id uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (persona_id, version)
);

CREATE INDEX personality_version_persona_created
    ON personality_version (persona_id, version DESC);

CREATE TABLE personality_state (
    persona_id uuid PRIMARY KEY REFERENCES persona(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    tone_tags text[] NOT NULL DEFAULT ARRAY[]::text[],
    tastes text[] NOT NULL DEFAULT ARRAY[]::text[],
    habits text[] NOT NULL DEFAULT ARRAY[]::text[],
    relationship_warmth double precision NOT NULL DEFAULT 0.5
        CHECK (relationship_warmth >= 0 AND relationship_warmth <= 1),
    relationship_playfulness double precision NOT NULL DEFAULT 0.3
        CHECK (relationship_playfulness >= 0 AND relationship_playfulness <= 1),
    relationship_formality double precision NOT NULL DEFAULT 0.5
        CHECK (relationship_formality >= 0 AND relationship_formality <= 1),
    window_started_at timestamptz,
    window_warmth_delta double precision NOT NULL DEFAULT 0,
    window_playfulness_delta double precision NOT NULL DEFAULT 0,
    window_formality_delta double precision NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (persona_id, version) REFERENCES personality_version(persona_id, version)
);

-- Backfill existing personas with an initial mutable-trait version.
INSERT INTO personality_version (id, persona_id, version, parent_version, editor, reason)
SELECT gen_random_uuid(), p.id, 1, NULL, 'user', 'initial'
FROM persona p
WHERE NOT EXISTS (
    SELECT 1 FROM personality_version v WHERE v.persona_id = p.id
);

INSERT INTO personality_state (persona_id, version)
SELECT p.id, 1
FROM persona p
ON CONFLICT (persona_id) DO NOTHING;

-- Preserve the user-owned Personality base versions that existed before this migration.
CREATE TABLE personality_base_version (
    persona_id uuid NOT NULL REFERENCES persona(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    parent_version integer,
    tone text NOT NULL CHECK (length(tone) BETWEEN 1 AND 500),
    system_prompt_cipher bytea,
    system_prompt_key_version integer,
    editor text NOT NULL CHECK (editor IN ('initial', 'user', 'neutral_calibration')),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (persona_id, version),
    CONSTRAINT personality_base_prompt_envelope CHECK (
        (system_prompt_cipher IS NULL AND system_prompt_key_version IS NULL)
        OR (
            system_prompt_cipher IS NOT NULL
            AND system_prompt_key_version IS NOT NULL
            AND system_prompt_key_version > 0
        )
    )
);

INSERT INTO personality_base_version (
    persona_id, version, parent_version, tone,
    system_prompt_cipher, system_prompt_key_version, editor, reason, created_at
)
SELECT persona_id, version, NULL, tone,
       base_system_prompt_cipher, base_system_prompt_key_version,
       CASE WHEN version = 1 THEN 'initial' ELSE 'user' END,
       CASE WHEN version = 1 THEN 'initial' ELSE 'migrated current base' END,
       now()
FROM persona_traits;

CREATE TABLE personality_calibration (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    character_id uuid NOT NULL REFERENCES character_bundle(id) ON DELETE CASCADE,
    idempotency_key uuid NOT NULL,
    request_hash bytea NOT NULL,
    status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    expected_version integer NOT NULL CHECK (expected_version > 0),
    input_tone text NOT NULL CHECK (length(input_tone) BETWEEN 1 AND 500),
    input_system_prompt_cipher bytea,
    input_system_prompt_key_version integer,
    proposed_tone text,
    proposed_system_prompt_cipher bytea,
    proposed_system_prompt_key_version integer,
    applied_character_version integer,
    applied_base_version integer,
    emotion_event_id uuid,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (owner_id, idempotency_key),
    CHECK (
        (input_system_prompt_cipher IS NULL AND input_system_prompt_key_version IS NULL)
        OR (
            input_system_prompt_cipher IS NOT NULL
            AND input_system_prompt_key_version IS NOT NULL
            AND input_system_prompt_key_version > 0
        )
    ),
    CHECK (
        (proposed_system_prompt_cipher IS NULL AND proposed_system_prompt_key_version IS NULL)
        OR (
            proposed_system_prompt_cipher IS NOT NULL
            AND proposed_system_prompt_key_version IS NOT NULL
            AND proposed_system_prompt_key_version > 0
        )
    )
);

CREATE INDEX personality_calibration_character_created
    ON personality_calibration (owner_id, character_id, created_at DESC, id);

INSERT INTO schema_version (version) VALUES (14);

COMMIT;
