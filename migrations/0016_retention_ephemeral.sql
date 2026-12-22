BEGIN;

-- FR-10 / ADR-005: owner-selected original text retention, conversation archive,
-- and deletion propagation for memory/conversation originals.
-- Ephemeral conversations are never inserted into these tables.

CREATE TABLE retention_policy (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL UNIQUE REFERENCES owner(id),
    retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 3650),
    archive_days integer CHECK (archive_days IS NULL OR archive_days BETWEEN 1 AND 3650),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE conversation ADD COLUMN status text NOT NULL DEFAULT 'open';
ALTER TABLE conversation ADD CONSTRAINT conversation_status_check
    CHECK (status IN ('open', 'archived'));
ALTER TABLE conversation ADD COLUMN archived_at timestamptz;
ALTER TABLE conversation ADD COLUMN retention_policy_id uuid REFERENCES retention_policy(id);

-- Original text TTL: expired rows keep only the row identity and timestamps so
-- memory provenance stays minimal and non-identifying.
ALTER TABLE message ADD COLUMN expires_at timestamptz;
ALTER TABLE message ADD COLUMN expired_at timestamptz;
ALTER TABLE message ALTER COLUMN content_cipher DROP NOT NULL;
ALTER TABLE message ALTER COLUMN key_version DROP NOT NULL;
ALTER TABLE message ADD CONSTRAINT message_expiry_pair
    CHECK (
        (content_cipher IS NULL) = (expired_at IS NOT NULL)
        AND (key_version IS NULL) = (expired_at IS NOT NULL)
    );

CREATE INDEX message_expires_at ON message (expires_at) WHERE expired_at IS NULL;

-- Deletion propagation outbox (memory/conversation/message deletions).
CREATE TABLE outbox (
    event_id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    topic text NOT NULL,
    entity_type text NOT NULL,
    entity_id uuid NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    schema_version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    retry_state text NOT NULL DEFAULT 'pending'
);

CREATE INDEX outbox_unpublished ON outbox (created_at) WHERE published_at IS NULL;
CREATE INDEX outbox_entity ON outbox (entity_type, entity_id);

ALTER TABLE deletion_tombstone DROP CONSTRAINT IF EXISTS deletion_tombstone_entity_type_check;
ALTER TABLE deletion_tombstone ADD CONSTRAINT deletion_tombstone_entity_type_check
    CHECK (entity_type IN ('memory', 'conversation', 'message'));

INSERT INTO schema_version (version) VALUES (16);

COMMIT;
