BEGIN;

CREATE TABLE conversation (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    persona_id uuid NOT NULL,
    character_id uuid,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    version bigint NOT NULL DEFAULT 1,
    message_sequence bigint NOT NULL DEFAULT 0,
    event_sequence bigint NOT NULL DEFAULT 0,
    FOREIGN KEY (persona_id, owner_id) REFERENCES persona(id, owner_id),
    FOREIGN KEY (character_id, persona_id) REFERENCES character_bundle(id, persona_id)
);

CREATE UNIQUE INDEX conversation_active_singleton ON conversation ((true)) WHERE active;

CREATE TABLE chat_job (
    id uuid PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversation(id),
    input_sequence bigint NOT NULL,
    idempotency_key uuid NOT NULL,
    trace_id uuid NOT NULL,
    state text NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    checkpoint text NOT NULL DEFAULT 'admitted'
        CHECK (checkpoint IN ('admitted', 'provider_started', 'terminal')),
    cancel_requested boolean NOT NULL DEFAULT false,
    lease_owner uuid,
    lease_until timestamptz,
    error_code text,
    version bigint NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, idempotency_key),
    UNIQUE (id, conversation_id),
    CHECK ((state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL))
);

CREATE INDEX chat_job_pending ON chat_job (conversation_id, input_sequence)
    WHERE state IN ('queued', 'running');

CREATE UNIQUE INDEX chat_job_single_running ON chat_job ((true)) WHERE state = 'running';

CREATE TABLE chat_attempt (
    id uuid PRIMARY KEY,
    job_id uuid NOT NULL UNIQUE REFERENCES chat_job(id),
    worker_id uuid NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    error_code text
);

CREATE TABLE message (
    id uuid PRIMARY KEY,
    conversation_id uuid NOT NULL,
    turn_id uuid NOT NULL,
    sequence bigint NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content_cipher bytea NOT NULL,
    key_version integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (conversation_id, sequence),
    UNIQUE (turn_id, role),
    FOREIGN KEY (turn_id, conversation_id) REFERENCES chat_job(id, conversation_id)
);

CREATE TABLE chat_outbox (
    event_id uuid PRIMARY KEY,
    conversation_id uuid NOT NULL,
    stream_id uuid NOT NULL,
    seq bigint NOT NULL,
    schema_version integer NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    type text NOT NULL CHECK (type IN (
        'chat.queued', 'chat.started', 'chat.delta', 'chat.completed', 'chat.failed', 'chat.cancelled'
    )),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    trace_id uuid NOT NULL,
    content_cipher bytea,
    key_version integer,
    error_code text,
    UNIQUE (conversation_id, seq),
    FOREIGN KEY (stream_id, conversation_id) REFERENCES chat_job(id, conversation_id),
    CHECK ((content_cipher IS NULL) = (key_version IS NULL)),
    CHECK ((type = 'chat.delta') = (content_cipher IS NOT NULL)),
    CHECK ((type = 'chat.failed') = (error_code IS NOT NULL))
);

INSERT INTO schema_version (version) VALUES (4);

COMMIT;
