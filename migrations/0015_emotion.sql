BEGIN;

-- Emotion/relationship state is owned by the single active emotion engine.
-- Kept additive and independent from character-bundle migrations so only the
-- filename/version needs renumbering when concurrent migration branches merge.
CREATE TABLE emotion_state (
    persona_id uuid PRIMARY KEY REFERENCES persona(id) ON DELETE CASCADE,
    valence double precision NOT NULL DEFAULT 0
        CHECK (valence >= -1 AND valence <= 1),
    arousal double precision NOT NULL DEFAULT 0.35
        CHECK (arousal >= 0 AND arousal <= 1),
    dominance double precision NOT NULL DEFAULT 0.5
        CHECK (dominance >= 0 AND dominance <= 1),
    energy double precision NOT NULL DEFAULT 0.5
        CHECK (energy >= 0 AND energy <= 1),
    expression_hint jsonb,
    last_event_at timestamptz NOT NULL DEFAULT now(),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    CHECK (expression_hint IS NULL OR jsonb_typeof(expression_hint) = 'object')
);

CREATE TABLE relationship_state (
    persona_id uuid PRIMARY KEY REFERENCES persona(id) ON DELETE CASCADE,
    affection double precision NOT NULL DEFAULT 0.4
        CHECK (affection >= 0 AND affection <= 1),
    familiarity double precision NOT NULL DEFAULT 0.25
        CHECK (familiarity >= 0 AND familiarity <= 1),
    window_started_at timestamptz,
    window_affection_delta double precision NOT NULL DEFAULT 0,
    window_familiarity_delta double precision NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0)
);

CREATE TABLE emotion_event (
    event_id uuid PRIMARY KEY,
    persona_id uuid NOT NULL REFERENCES persona(id) ON DELETE CASCADE,
    context_ref uuid,
    source text NOT NULL CHECK (source IN ('emotion_role', 'neutral_calibration')),
    validated_delta jsonb NOT NULL
        CHECK (jsonb_typeof(validated_delta) = 'object'),
    expression jsonb
        CHECK (expression IS NULL OR jsonb_typeof(expression) = 'object'),
    reason text NOT NULL CHECK (length(reason) <= 200),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    owner_epoch bigint NOT NULL CHECK (owner_epoch > 0)
);

CREATE INDEX emotion_event_persona_occurred
    ON emotion_event (persona_id, occurred_at DESC, event_id DESC);

CREATE TABLE emotion_engine_owner (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    instance_id uuid NOT NULL,
    owner_epoch bigint NOT NULL CHECK (owner_epoch > 0),
    lease_until timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE settings (
    scope text NOT NULL,
    key text NOT NULL,
    value jsonb NOT NULL,
    schema_version integer NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, key)
);

INSERT INTO schema_version (version)
    SELECT COALESCE(MAX(version), 0) + 1 FROM schema_version;

COMMIT;
