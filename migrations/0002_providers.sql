BEGIN;

CREATE TABLE secret_ref (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    logical_ref text NOT NULL,
    key_version integer NOT NULL CHECK (key_version > 0),
    secret_cipher bytea NOT NULL,
    rotated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, logical_ref)
);

CREATE TABLE provider (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    kind text NOT NULL CHECK (kind IN (
        'llm', 'stt', 'tts', 'embedding', 'vision'
    )),
    provider_key text NOT NULL,
    adapter_type text NOT NULL CHECK (adapter_type IN (
        'openai_compatible', 'typecast'
    )),
    endpoint text NOT NULL,
    model_or_voice text,
    secret_ref_id uuid REFERENCES secret_ref(id) ON DELETE SET NULL,
    key_scope_hash text,
    max_concurrent_requests integer NOT NULL DEFAULT 1 CHECK (max_concurrent_requests = 1),
    capability jsonb NOT NULL DEFAULT '{"schema_version": 1}'::jsonb
        CHECK (capability ? 'schema_version' AND capability->>'schema_version' = '1'),
    capabilities text[] NOT NULL DEFAULT ARRAY['llm']::text[]
        CHECK (
            cardinality(capabilities) >= 1
            AND capabilities <@ ARRAY['llm', 'stt', 'tts', 'embedding', 'vision']::text[]
        ),
    capability_models jsonb NOT NULL DEFAULT '{"schema_version": 1, "models": {}}'::jsonb
        CHECK (
            capability_models ? 'schema_version'
            AND capability_models->>'schema_version' = '1'
            AND jsonb_typeof(capability_models->'models') = 'object'
        ),
    capability_speech_options jsonb NOT NULL
        DEFAULT '{"schema_version":1,"stt":null,"tts":null}'::jsonb
        CHECK (
            jsonb_typeof(capability_speech_options) = 'object'
            AND capability_speech_options ? 'schema_version'
            AND capability_speech_options->>'schema_version' = '1'
        ),
    timeout_seconds double precision NOT NULL DEFAULT 60.0 CHECK (timeout_seconds > 0),
    is_default boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT true,
    allow_fallback boolean NOT NULL DEFAULT false,
    fallback_order integer NOT NULL DEFAULT 0 CHECK (fallback_order >= 0),
    policy_version integer NOT NULL DEFAULT 1 CHECK (policy_version > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT provider_owner_key_unique UNIQUE (owner_id, provider_key),
    CONSTRAINT provider_id_owner_unique UNIQUE (id, owner_id)
);

CREATE UNIQUE INDEX provider_llm_key_scope_unique
    ON provider (owner_id, key_scope_hash)
    WHERE 'llm' = ANY(capabilities) AND key_scope_hash IS NOT NULL;

CREATE UNIQUE INDEX provider_default_llm_unique
    ON provider (owner_id)
    WHERE 'llm' = ANY(capabilities) AND is_default;

CREATE TABLE usage_policy (
    provider_id uuid PRIMARY KEY REFERENCES provider(id) ON DELETE CASCADE,
    metric text NOT NULL CHECK (metric IN ('requests', 'tokens', 'cost')),
    window_unit text NOT NULL CHECK (window_unit IN ('day', 'month')),
    mode text NOT NULL CHECK (mode IN ('unlimited', 'soft', 'hard')),
    threshold double precision CHECK (threshold IS NULL OR threshold >= 0),
    cost_per_1k_input_tokens double precision CHECK (cost_per_1k_input_tokens IS NULL OR cost_per_1k_input_tokens >= 0),
    cost_per_1k_output_tokens double precision CHECK (cost_per_1k_output_tokens IS NULL OR cost_per_1k_output_tokens >= 0),
    currency text NOT NULL DEFAULT 'USD',
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    CHECK ((mode = 'unlimited') = (threshold IS NULL))
);

CREATE TABLE usage_ledger (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    provider_id uuid NOT NULL REFERENCES provider(id) ON DELETE CASCADE,
    provider_key text NOT NULL,
    request_id uuid NOT NULL,
    model text NOT NULL,
    outcome text NOT NULL,
    error_code text,
    prompt_tokens integer NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens integer NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    total_tokens integer NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    measured boolean NOT NULL DEFAULT true,
    latency_ms integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
    ttft_ms integer,
    estimated_cost double precision,
    currency text NOT NULL DEFAULT 'USD',
    soft_limit_warning boolean NOT NULL DEFAULT false,
    occurred_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX usage_ledger_provider_time
    ON usage_ledger (owner_id, provider_id, occurred_at DESC);

CREATE TABLE gateway_request (
    request_id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    provider_id uuid NOT NULL REFERENCES provider(id) ON DELETE CASCADE,
    key_scope_hash text NOT NULL,
    lifecycle_state text NOT NULL CHECK (lifecycle_state IN ('active', 'completed', 'cancelled', 'failed', 'unknown')),
    remote_id text,
    owner_epoch bigint NOT NULL CHECK (owner_epoch >= 0),
    unknown_status text,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz
);

CREATE INDEX gateway_request_provider_state
    ON gateway_request (owner_id, provider_id, started_at DESC);

CREATE TABLE provider_audit (
    event_id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    provider_id uuid REFERENCES provider(id) ON DELETE SET NULL,
    action text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    record jsonb NOT NULL CHECK (record ? 'schema_version' AND record->>'schema_version' = '1')
);

CREATE INDEX provider_audit_owner_time
    ON provider_audit (owner_id, occurred_at DESC);

REVOKE UPDATE, DELETE, TRUNCATE ON provider_audit FROM PUBLIC;

INSERT INTO schema_version (version) VALUES (2);

COMMIT;
