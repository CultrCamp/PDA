BEGIN;

CREATE TABLE target (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    slug text NOT NULL CHECK (length(slug) > 0),
    kind text NOT NULL CHECK (kind IN ('host', 'service', 'container', 'database', 'network', 'endpoint')),
    notes_ciphertext bytea,
    key_version integer CHECK (key_version > 0),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    UNIQUE (id, owner_id),
    CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
    CHECK ((notes_ciphertext IS NULL) = (deleted_at IS NOT NULL)),
    CHECK ((key_version IS NULL) = (deleted_at IS NOT NULL))
);
CREATE UNIQUE INDEX target_active_slug ON target (owner_id, lower(slug)) WHERE status = 'active';

CREATE TABLE target_dependency (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    from_target_id uuid NOT NULL,
    to_target_id uuid NOT NULL,
    dependency_kind text NOT NULL CHECK (
        dependency_kind IN ('depends_on', 'routes_to', 'backs_up', 'monitors', 'hosted_on')
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (from_target_id <> to_target_id),
    UNIQUE (owner_id, from_target_id, to_target_id, dependency_kind),
    FOREIGN KEY (from_target_id, owner_id) REFERENCES target(id, owner_id),
    FOREIGN KEY (to_target_id, owner_id) REFERENCES target(id, owner_id)
);

CREATE TABLE embedding_space (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    provider_id text NOT NULL,
    model text NOT NULL,
    dimension integer NOT NULL CHECK (dimension BETWEEN 1 AND 16000),
    metric text NOT NULL CHECK (metric IN ('cosine', 'l2', 'ip')),
    space_version integer NOT NULL CHECK (space_version > 0),
    index_version integer NOT NULL CHECK (index_version > 0),
    state text NOT NULL CHECK (state IN ('building', 'ready', 'active', 'failed', 'retired')),
    indexed_chunks integer NOT NULL CHECK (indexed_chunks >= 0),
    total_chunks integer NOT NULL CHECK (total_chunks >= 0),
    last_error text,
    created_at timestamptz NOT NULL,
    activated_at timestamptz,
    updated_at timestamptz NOT NULL,
    UNIQUE (id, owner_id, dimension, metric),
    UNIQUE (owner_id, space_version)
);
CREATE UNIQUE INDEX embedding_space_active ON embedding_space (owner_id) WHERE state = 'active';
CREATE UNIQUE INDEX embedding_space_building ON embedding_space (owner_id) WHERE state = 'building';

ALTER TABLE character_bundle ADD CONSTRAINT character_bundle_id_owner_unique UNIQUE (id, owner_id);

CREATE TABLE knowledge_document (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    area text NOT NULL CHECK (area IN ('personal', 'knowledge', 'infrastructure', 'external', 'self')),
    scope_kind text NOT NULL CHECK (scope_kind IN ('owner_shared', 'character')),
    character_id uuid,
    title_ciphertext bytea NOT NULL,
    body_ciphertext bytea NOT NULL,
    citation_ciphertext bytea NOT NULL,
    key_version integer NOT NULL CHECK (key_version > 0),
    content_hash text NOT NULL,
    fts_indexed_hash text,
    index_version integer NOT NULL DEFAULT 1 CHECK (index_version > 0),
    version bigint NOT NULL CHECK (version > 0),
    origin_ref uuid[] NOT NULL,
    source_kind text NOT NULL CHECK (source_kind IN ('conversation', 'document', 'external', 'manual', 'system')),
    source_time timestamptz,
    expires_at timestamptz,
    fact_kind text NOT NULL CHECK (fact_kind IN ('explicit', 'inferred', 'verified_external')),
    confidence double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    pinned boolean NOT NULL,
    status text NOT NULL CHECK (status IN ('active', 'pending_review', 'archived', 'merged', 'deleted')),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    deleted_at timestamptz,
    CHECK ((scope_kind = 'owner_shared') = (character_id IS NULL)),
    CHECK (area <> 'self' OR scope_kind = 'character'),
    CHECK (area <> 'infrastructure' OR scope_kind = 'owner_shared'),
    CHECK ((status = 'deleted') = (deleted_at IS NOT NULL)),
    UNIQUE (id, owner_id),
    UNIQUE (id, owner_id, area),
    UNIQUE (id, owner_id, area, scope_kind),
    FOREIGN KEY (character_id, owner_id) REFERENCES character_bundle(id, owner_id)
);
CREATE INDEX knowledge_document_scope ON knowledge_document
    (owner_id, area, scope_kind, character_id, expires_at)
    WHERE status = 'active' AND deleted_at IS NULL;

CREATE TABLE knowledge_document_target (
    document_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    target_id uuid NOT NULL,
    area text NOT NULL DEFAULT 'infrastructure' CHECK (area = 'infrastructure'),
    scope_kind text NOT NULL DEFAULT 'owner_shared' CHECK (scope_kind = 'owner_shared'),
    PRIMARY KEY (document_id, target_id),
    FOREIGN KEY (document_id, owner_id, area, scope_kind)
        REFERENCES knowledge_document(id, owner_id, area, scope_kind),
    FOREIGN KEY (target_id, owner_id) REFERENCES target(id, owner_id)
);
CREATE INDEX knowledge_document_target_reverse ON knowledge_document_target (owner_id, target_id);

CREATE TABLE knowledge_chunk (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    area text NOT NULL,
    document_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    chunk_ciphertext bytea NOT NULL,
    key_version integer NOT NULL CHECK (key_version > 0),
    chunk_hash text NOT NULL,
    token_estimate integer NOT NULL CHECK (token_estimate > 0),
    index_version integer NOT NULL CHECK (index_version > 0),
    UNIQUE (area, id, owner_id, document_id),
    UNIQUE (document_id, ordinal) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (document_id, owner_id, area)
        REFERENCES knowledge_document(id, owner_id, area)
);

CREATE TABLE knowledge_conflict_link (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL,
    from_document_id uuid NOT NULL,
    to_document_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('contradicts', 'supersedes', 'merges', 'related')),
    resolution_state text NOT NULL CHECK (resolution_state IN ('open', 'resolved', 'dismissed')),
    note_ciphertext bytea NOT NULL,
    key_version integer NOT NULL CHECK (key_version > 0),
    created_at timestamptz NOT NULL,
    CHECK (from_document_id <> to_document_id),
    FOREIGN KEY (from_document_id, owner_id) REFERENCES knowledge_document(id, owner_id),
    FOREIGN KEY (to_document_id, owner_id) REFERENCES knowledge_document(id, owner_id)
);

CREATE TABLE knowledge_fts_index (
    area text NOT NULL,
    chunk_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    document_id uuid NOT NULL,
    scope_kind text NOT NULL CHECK (scope_kind IN ('owner_shared', 'character')),
    character_id uuid,
    tsv tsvector NOT NULL,
    CHECK ((scope_kind = 'owner_shared') = (character_id IS NULL)),
    PRIMARY KEY (area, chunk_id),
    FOREIGN KEY (document_id, owner_id, area, scope_kind)
        REFERENCES knowledge_document(id, owner_id, area, scope_kind),
    FOREIGN KEY (character_id, owner_id) REFERENCES character_bundle(id, owner_id),
    FOREIGN KEY (area, chunk_id, owner_id, document_id)
        REFERENCES knowledge_chunk(area, id, owner_id, document_id) ON DELETE CASCADE
) PARTITION BY LIST (area);
CREATE TABLE knowledge_fts_index_personal PARTITION OF knowledge_fts_index FOR VALUES IN ('personal');
CREATE TABLE knowledge_fts_index_knowledge PARTITION OF knowledge_fts_index FOR VALUES IN ('knowledge');
CREATE TABLE knowledge_fts_index_infrastructure PARTITION OF knowledge_fts_index FOR VALUES IN ('infrastructure');
CREATE TABLE knowledge_fts_index_external PARTITION OF knowledge_fts_index FOR VALUES IN ('external');
CREATE TABLE knowledge_fts_index_self PARTITION OF knowledge_fts_index FOR VALUES IN ('self');
CREATE INDEX knowledge_fts_gin ON knowledge_fts_index USING gin (tsv);
CREATE INDEX knowledge_fts_scope ON knowledge_fts_index
    (owner_id, area, scope_kind, character_id, document_id);

CREATE TABLE search_vector (
    area text NOT NULL,
    chunk_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    document_id uuid NOT NULL,
    space_id uuid NOT NULL,
    dimension integer NOT NULL,
    metric text NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (area, space_id, chunk_id),
    CHECK (vector_dims(embedding) = dimension),
    FOREIGN KEY (area, chunk_id, owner_id, document_id)
        REFERENCES knowledge_chunk(area, id, owner_id, document_id) ON DELETE CASCADE,
    FOREIGN KEY (space_id, owner_id, dimension, metric)
        REFERENCES embedding_space(id, owner_id, dimension, metric)
) PARTITION BY LIST (area);
CREATE TABLE search_vector_personal PARTITION OF search_vector FOR VALUES IN ('personal');
CREATE TABLE search_vector_knowledge PARTITION OF search_vector FOR VALUES IN ('knowledge');
CREATE TABLE search_vector_infrastructure PARTITION OF search_vector FOR VALUES IN ('infrastructure');
CREATE TABLE search_vector_external PARTITION OF search_vector FOR VALUES IN ('external');
CREATE TABLE search_vector_self PARTITION OF search_vector FOR VALUES IN ('self');
CREATE INDEX search_vector_prefilter ON search_vector (owner_id, area, space_id, document_id);
CREATE INDEX search_vector_chunk ON search_vector (area, chunk_id);
CREATE INDEX search_vector_cosine_64 ON search_vector
    USING hnsw ((embedding::halfvec(64)) halfvec_cosine_ops)
    WHERE metric = 'cosine' AND dimension = 64;
CREATE INDEX search_vector_cosine_768 ON search_vector
    USING hnsw ((embedding::halfvec(768)) halfvec_cosine_ops)
    WHERE metric = 'cosine' AND dimension = 768;
CREATE INDEX search_vector_cosine_1024 ON search_vector
    USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops)
    WHERE metric = 'cosine' AND dimension = 1024;
CREATE INDEX search_vector_cosine_1536 ON search_vector
    USING hnsw ((embedding::halfvec(1536)) halfvec_cosine_ops)
    WHERE metric = 'cosine' AND dimension = 1536;
CREATE INDEX search_vector_cosine_3072 ON search_vector
    USING hnsw ((embedding::halfvec(3072)) halfvec_cosine_ops)
    WHERE metric = 'cosine' AND dimension = 3072;

CREATE VIEW v_active_fts_candidates WITH (security_barrier = true) AS
SELECT i.*, d.updated_at, d.expires_at, d.confidence, d.pinned,
       d.status, d.deleted_at, c.chunk_hash, c.token_estimate
FROM knowledge_fts_index i
JOIN knowledge_chunk c ON (c.area, c.id, c.owner_id, c.document_id) =
    (i.area, i.chunk_id, i.owner_id, i.document_id)
JOIN knowledge_document d ON (d.id, d.owner_id, d.area) = (i.document_id, i.owner_id, i.area)
WHERE d.status = 'active' AND d.deleted_at IS NULL AND d.fts_indexed_hash = d.content_hash
    AND i.scope_kind = d.scope_kind AND i.character_id IS NOT DISTINCT FROM d.character_id;

CREATE VIEW v_active_vector_candidates WITH (security_barrier = true) AS
SELECT i.*, d.scope_kind, d.character_id, d.updated_at, d.expires_at, d.confidence, d.pinned,
       d.status, d.deleted_at, c.chunk_hash, c.token_estimate
FROM search_vector i
JOIN knowledge_chunk c ON (c.area, c.id, c.owner_id, c.document_id) =
    (i.area, i.chunk_id, i.owner_id, i.document_id)
JOIN knowledge_document d ON (d.id, d.owner_id, d.area) = (i.document_id, i.owner_id, i.area)
JOIN embedding_space s ON (s.id, s.owner_id) = (i.space_id, i.owner_id)
WHERE d.status = 'active' AND d.deleted_at IS NULL AND s.state = 'active';

ALTER TABLE deletion_tombstone DROP CONSTRAINT IF EXISTS deletion_tombstone_entity_type_check;
ALTER TABLE deletion_tombstone ADD CONSTRAINT deletion_tombstone_entity_type_check
    CHECK (entity_type IN ('memory', 'conversation', 'message', 'character',
                           'knowledge_document', 'knowledge_chunk', 'target'));

INSERT INTO schema_version (version) VALUES (17);

COMMIT;
