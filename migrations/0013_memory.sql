BEGIN;

-- Evidence-based long-term memory with explicit scope, provenance and tombstone.
CREATE TABLE memory (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    scope_kind text NOT NULL CHECK (scope_kind IN ('owner_shared', 'character')),
    character_id uuid REFERENCES character_bundle(id),
    area text NOT NULL CHECK (area IN (
        'personal', 'knowledge', 'infrastructure', 'external', 'self'
    )),
    type text NOT NULL CHECK (type IN (
        'short_term', 'episodic', 'semantic', 'procedural', 'relational', 'self'
    )),
    layer text NOT NULL CHECK (layer IN (
        'core', 'working', 'recent', 'long_term', 'archive'
    )),
    content text NOT NULL CHECK (length(content) BETWEEN 1 AND 4000),
    normalized_content text NOT NULL CHECK (length(normalized_content) >= 1),
    fact_kind text NOT NULL CHECK (fact_kind IN (
        'explicit', 'inferred', 'verified_external'
    )),
    confidence double precision NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    importance double precision NOT NULL CHECK (importance >= 0 AND importance <= 1),
    valid_from timestamptz,
    valid_to timestamptz,
    pinned boolean NOT NULL DEFAULT false,
    status text NOT NULL CHECK (status IN (
        'active', 'pending_review', 'archived', 'merged', 'deleted'
    )),
    current_revision_id uuid NOT NULL,
    last_accessed timestamptz,
    expires_at timestamptz,
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((scope_kind = 'owner_shared') = (character_id IS NULL)),
    CHECK (valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from),
    CHECK (scope_kind = 'character' OR type NOT IN ('episodic', 'relational', 'self')),
    CHECK (scope_kind = 'character' OR area <> 'self')
);

CREATE INDEX memory_owner_scope_status
    ON memory (owner_id, scope_kind, character_id, area, status);
CREATE INDEX memory_owner_updated
    ON memory (owner_id, updated_at DESC, id);
CREATE INDEX memory_owner_normalized
    ON memory (owner_id, normalized_content);

CREATE TABLE memory_revision (
    id uuid PRIMARY KEY,
    memory_id uuid NOT NULL REFERENCES memory(id) ON DELETE CASCADE,
    parent_id uuid REFERENCES memory_revision(id),
    content text NOT NULL CHECK (length(content) BETWEEN 1 AND 4000),
    fact_kind text NOT NULL CHECK (fact_kind IN (
        'explicit', 'inferred', 'verified_external'
    )),
    confidence double precision NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    valid_from timestamptz,
    valid_to timestamptz,
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
    actor text NOT NULL CHECK (actor IN (
        'user', 'memory_role', 'experience', 'neutral_calibration', 'system'
    )),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from)
);

CREATE INDEX memory_revision_memory_created
    ON memory_revision (memory_id, created_at, id);

CREATE TABLE memory_source (
    id uuid PRIMARY KEY,
    memory_revision_id uuid NOT NULL REFERENCES memory_revision(id) ON DELETE CASCADE,
    source_kind text NOT NULL CHECK (source_kind IN (
        'conversation', 'document', 'external', 'manual', 'system'
    )),
    source_character_id uuid REFERENCES character_bundle(id),
    conversation_id uuid,
    turn_id uuid,
    message_id uuid,
    ref_id uuid,
    source_time timestamptz,
    citation_label text NOT NULL DEFAULT '' CHECK (length(citation_label) <= 200),
    source_deleted boolean NOT NULL DEFAULT false
);

CREATE INDEX memory_source_revision ON memory_source (memory_revision_id);

CREATE TABLE memory_link (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    from_memory_id uuid NOT NULL REFERENCES memory(id) ON DELETE CASCADE,
    to_memory_id uuid NOT NULL REFERENCES memory(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN (
        'contradicts', 'merges', 'supersedes', 'related'
    )),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (from_memory_id, to_memory_id, kind)
);

CREATE INDEX memory_link_from ON memory_link (owner_id, from_memory_id);
CREATE INDEX memory_link_to ON memory_link (owner_id, to_memory_id);

CREATE TABLE deletion_tombstone (
    entity_type text NOT NULL CHECK (entity_type IN ('memory')),
    entity_id uuid NOT NULL,
    deleted_at timestamptz NOT NULL DEFAULT now(),
    scope_kind text NOT NULL CHECK (scope_kind IN ('owner_shared', 'character')),
    version bigint NOT NULL CHECK (version > 0),
    propagation_state text NOT NULL DEFAULT 'pending'
        CHECK (propagation_state IN ('pending', 'propagated')),
    PRIMARY KEY (entity_type, entity_id)
);

INSERT INTO schema_version (version) VALUES (13);

COMMIT;
