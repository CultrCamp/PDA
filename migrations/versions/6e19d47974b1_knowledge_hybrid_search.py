"""0017_knowledge_hybrid_search.sql

Revision ID: 6e19d47974b1
Revises: ccdc31d4064d
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision = "6e19d47974b1"
down_revision = "ccdc31d4064d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "target",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("slug", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("notes_ciphertext", sa.LargeBinary, nullable=True),
        sa.Column("key_version", sa.Integer, nullable=True),
        sa.Column(
            "status", sa.Text, nullable=False, server_default=sa.text("'active'")
        ),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("id", "owner_id", name="target_id_owner_id_key"),
        sa.CheckConstraint("length(slug) > 0", name="target_slug_check"),
        sa.CheckConstraint(
            "kind IN ('host', 'service', 'container', 'database', 'network', 'endpoint')",
            name="target_kind_check",
        ),
        sa.CheckConstraint(
            "key_version IS NULL OR key_version > 0", name="target_key_version_check"
        ),
        sa.CheckConstraint("status IN ('active', 'deleted')", name="target_status_check"),
        sa.CheckConstraint("version > 0", name="target_version_check"),
        sa.CheckConstraint(
            "(status = 'deleted') = (deleted_at IS NOT NULL)", name="target_check"
        ),
        sa.CheckConstraint(
            "(notes_ciphertext IS NULL) = (deleted_at IS NOT NULL)", name="target_check1"
        ),
        sa.CheckConstraint(
            "(key_version IS NULL) = (deleted_at IS NOT NULL)", name="target_check2"
        ),
    )
    op.create_index(
        "target_active_slug",
        "target",
        ["owner_id", sa.text("lower(slug)")],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "target_dependency",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("from_target_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("to_target_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("dependency_kind", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "owner_id",
            "from_target_id",
            "to_target_id",
            "dependency_kind",
            name="target_dependency_owner_id_from_target_id_to_target_i_key",
        ),
        sa.ForeignKeyConstraint(
            ["from_target_id", "owner_id"],
            ["target.id", "target.owner_id"],
            name="target_dependency_from_target_id_owner_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["to_target_id", "owner_id"],
            ["target.id", "target.owner_id"],
            name="target_dependency_to_target_id_owner_id_fkey",
        ),
        sa.CheckConstraint(
            "dependency_kind IN ('depends_on', 'routes_to', 'backs_up', 'monitors', 'hosted_on')",
            name="target_dependency_dependency_kind_check",
        ),
        sa.CheckConstraint("from_target_id <> to_target_id", name="target_dependency_check"),
    )
    op.create_table(
        "embedding_space",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("provider_id", sa.Text, nullable=False),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("dimension", sa.Integer, nullable=False),
        sa.Column("metric", sa.Text, nullable=False),
        sa.Column("space_version", sa.Integer, nullable=False),
        sa.Column("index_version", sa.Integer, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("indexed_chunks", sa.Integer, nullable=False),
        sa.Column("total_chunks", sa.Integer, nullable=False),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "id",
            "owner_id",
            "dimension",
            "metric",
            name="embedding_space_id_owner_id_dimension_metric_key",
        ),
        sa.UniqueConstraint(
            "owner_id", "space_version", name="embedding_space_owner_id_space_version_key"
        ),
        sa.CheckConstraint(
            "dimension BETWEEN 1 AND 16000", name="embedding_space_dimension_check"
        ),
        sa.CheckConstraint(
            "metric IN ('cosine', 'l2', 'ip')", name="embedding_space_metric_check"
        ),
        sa.CheckConstraint("space_version > 0", name="embedding_space_space_version_check"),
        sa.CheckConstraint("index_version > 0", name="embedding_space_index_version_check"),
        sa.CheckConstraint(
            "state IN ('building', 'ready', 'active', 'failed', 'retired')",
            name="embedding_space_state_check",
        ),
        sa.CheckConstraint("indexed_chunks >= 0", name="embedding_space_indexed_chunks_check"),
        sa.CheckConstraint("total_chunks >= 0", name="embedding_space_total_chunks_check"),
    )
    op.create_index(
        "embedding_space_active",
        "embedding_space",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("state = 'active'"),
    )
    op.create_index(
        "embedding_space_building",
        "embedding_space",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("state = 'building'"),
    )
    op.create_unique_constraint(
        "character_bundle_id_owner_unique",
        "character_bundle",
        ["id", "owner_id"],
    )
    op.create_table(
        "knowledge_document",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("scope_kind", sa.Text, nullable=False),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("title_ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("body_ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("citation_ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column("content_hash", sa.Text, nullable=False),
        sa.Column("fts_indexed_hash", sa.Text, nullable=True),
        sa.Column(
            "index_version", sa.Integer, nullable=False, server_default=sa.text("1")
        ),
        sa.Column("version", sa.BigInteger, nullable=False),
        sa.Column("origin_ref", postgresql.ARRAY(sa.UUID(as_uuid=True)), nullable=False),
        sa.Column("source_kind", sa.Text, nullable=False),
        sa.Column("source_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fact_kind", sa.Text, nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("pinned", sa.Boolean, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("id", "owner_id", name="knowledge_document_id_owner_id_key"),
        sa.UniqueConstraint(
            "id", "owner_id", "area", name="knowledge_document_id_owner_id_area_key"
        ),
        sa.UniqueConstraint(
            "id",
            "owner_id",
            "area",
            "scope_kind",
            name="knowledge_document_id_owner_id_area_scope_kind_key",
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "owner_id"],
            ["character_bundle.id", "character_bundle.owner_id"],
            name="knowledge_document_character_id_owner_id_fkey",
        ),
        sa.CheckConstraint(
            "area IN ('personal', 'knowledge', 'infrastructure', 'external', 'self')",
            name="knowledge_document_area_check",
        ),
        sa.CheckConstraint(
            "scope_kind IN ('owner_shared', 'character')",
            name="knowledge_document_scope_kind_check",
        ),
        sa.CheckConstraint("key_version > 0", name="knowledge_document_key_version_check"),
        sa.CheckConstraint("index_version > 0", name="knowledge_document_index_version_check"),
        sa.CheckConstraint("version > 0", name="knowledge_document_version_check"),
        sa.CheckConstraint(
            "source_kind IN ('conversation', 'document', 'external', 'manual', 'system')",
            name="knowledge_document_source_kind_check",
        ),
        sa.CheckConstraint(
            "fact_kind IN ('explicit', 'inferred', 'verified_external')",
            name="knowledge_document_fact_kind_check",
        ),
        sa.CheckConstraint(
            "confidence BETWEEN 0 AND 1", name="knowledge_document_confidence_check"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'pending_review', 'archived', 'merged', 'deleted')",
            name="knowledge_document_status_check",
        ),
        sa.CheckConstraint(
            "(scope_kind = 'owner_shared') = (character_id IS NULL)",
            name="knowledge_document_check",
        ),
        sa.CheckConstraint(
            "area <> 'self' OR scope_kind = 'character'", name="knowledge_document_check1"
        ),
        sa.CheckConstraint(
            "area <> 'infrastructure' OR scope_kind = 'owner_shared'",
            name="knowledge_document_check2",
        ),
        sa.CheckConstraint(
            "(status = 'deleted') = (deleted_at IS NOT NULL)",
            name="knowledge_document_check3",
        ),
    )
    op.create_index(
        "knowledge_document_scope",
        "knowledge_document",
        ["owner_id", "area", "scope_kind", "character_id", "expires_at"],
        postgresql_where=sa.text("status = 'active' AND deleted_at IS NULL"),
    )
    op.create_table(
        "knowledge_document_target",
        sa.Column("document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("target_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "area", sa.Text, nullable=False, server_default=sa.text("'infrastructure'")
        ),
        sa.Column(
            "scope_kind", sa.Text, nullable=False, server_default=sa.text("'owner_shared'")
        ),
        sa.PrimaryKeyConstraint("document_id", "target_id"),
        sa.ForeignKeyConstraint(
            ["document_id", "owner_id", "area", "scope_kind"],
            [
                "knowledge_document.id",
                "knowledge_document.owner_id",
                "knowledge_document.area",
                "knowledge_document.scope_kind",
            ],
            name="knowledge_document_target_document_id_owner_id_area_scope__fkey",
        ),
        sa.ForeignKeyConstraint(
            ["target_id", "owner_id"],
            ["target.id", "target.owner_id"],
            name="knowledge_document_target_target_id_owner_id_fkey",
        ),
        sa.CheckConstraint("area = 'infrastructure'", name="knowledge_document_target_area_check"),
        sa.CheckConstraint(
            "scope_kind = 'owner_shared'",
            name="knowledge_document_target_scope_kind_check",
        ),
    )
    op.create_index(
        "knowledge_document_target_reverse",
        "knowledge_document_target",
        ["owner_id", "target_id"],
    )
    op.create_table(
        "knowledge_chunk",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("chunk_ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column("chunk_hash", sa.Text, nullable=False),
        sa.Column("token_estimate", sa.Integer, nullable=False),
        sa.Column("index_version", sa.Integer, nullable=False),
        sa.UniqueConstraint(
            "area",
            "id",
            "owner_id",
            "document_id",
            name="knowledge_chunk_area_id_owner_id_document_id_key",
        ),
        sa.UniqueConstraint(
            "document_id",
            "ordinal",
            name="knowledge_chunk_document_id_ordinal_key",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "owner_id", "area"],
            [
                "knowledge_document.id",
                "knowledge_document.owner_id",
                "knowledge_document.area",
            ],
            name="knowledge_chunk_document_id_owner_id_area_fkey",
        ),
        sa.CheckConstraint("ordinal >= 0", name="knowledge_chunk_ordinal_check"),
        sa.CheckConstraint("key_version > 0", name="knowledge_chunk_key_version_check"),
        sa.CheckConstraint("token_estimate > 0", name="knowledge_chunk_token_estimate_check"),
        sa.CheckConstraint("index_version > 0", name="knowledge_chunk_index_version_check"),
    )
    op.create_table(
        "knowledge_conflict_link",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("from_document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("to_document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("resolution_state", sa.Text, nullable=False),
        sa.Column("note_ciphertext", sa.LargeBinary, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["from_document_id", "owner_id"],
            ["knowledge_document.id", "knowledge_document.owner_id"],
            name="knowledge_conflict_link_from_document_id_owner_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["to_document_id", "owner_id"],
            ["knowledge_document.id", "knowledge_document.owner_id"],
            name="knowledge_conflict_link_to_document_id_owner_id_fkey",
        ),
        sa.CheckConstraint(
            "kind IN ('contradicts', 'supersedes', 'merges', 'related')",
            name="knowledge_conflict_link_kind_check",
        ),
        sa.CheckConstraint(
            "resolution_state IN ('open', 'resolved', 'dismissed')",
            name="knowledge_conflict_link_resolution_state_check",
        ),
        sa.CheckConstraint("key_version > 0", name="knowledge_conflict_link_key_version_check"),
        sa.CheckConstraint(
            "from_document_id <> to_document_id", name="knowledge_conflict_link_check"
        ),
    )
    op.create_table(
        "knowledge_fts_index",
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("chunk_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_kind", sa.Text, nullable=False),
        sa.Column("character_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("tsv", postgresql.TSVECTOR, nullable=False),
        sa.PrimaryKeyConstraint("area", "chunk_id"),
        sa.ForeignKeyConstraint(
            ["document_id", "owner_id", "area", "scope_kind"],
            [
                "knowledge_document.id",
                "knowledge_document.owner_id",
                "knowledge_document.area",
                "knowledge_document.scope_kind",
            ],
            name="knowledge_fts_index_document_id_owner_id_area_scope_kind_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["character_id", "owner_id"],
            ["character_bundle.id", "character_bundle.owner_id"],
            name="knowledge_fts_index_character_id_owner_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["area", "chunk_id", "owner_id", "document_id"],
            [
                "knowledge_chunk.area",
                "knowledge_chunk.id",
                "knowledge_chunk.owner_id",
                "knowledge_chunk.document_id",
            ],
            name="knowledge_fts_index_area_chunk_id_owner_id_document_id_fkey",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "scope_kind IN ('owner_shared', 'character')",
            name="knowledge_fts_index_scope_kind_check",
        ),
        sa.CheckConstraint(
            "(scope_kind = 'owner_shared') = (character_id IS NULL)",
            name="knowledge_fts_index_check",
        ),
        postgresql_partition_by="LIST (area)",
    )
    for area in ("personal", "knowledge", "infrastructure", "external", "self"):
        op.execute(
            f"CREATE TABLE knowledge_fts_index_{area} PARTITION OF knowledge_fts_index "
            f"FOR VALUES IN ('{area}')"
        )
    op.create_index(
        "knowledge_fts_gin", "knowledge_fts_index", ["tsv"], postgresql_using="gin"
    )
    op.create_index(
        "knowledge_fts_scope",
        "knowledge_fts_index",
        ["owner_id", "area", "scope_kind", "character_id", "document_id"],
    )
    op.create_table(
        "search_vector",
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("chunk_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("space_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("dimension", sa.Integer, nullable=False),
        sa.Column("metric", sa.Text, nullable=False),
        sa.Column("embedding", VECTOR, nullable=False),
        sa.PrimaryKeyConstraint("area", "space_id", "chunk_id"),
        sa.ForeignKeyConstraint(
            ["area", "chunk_id", "owner_id", "document_id"],
            [
                "knowledge_chunk.area",
                "knowledge_chunk.id",
                "knowledge_chunk.owner_id",
                "knowledge_chunk.document_id",
            ],
            name="search_vector_area_chunk_id_owner_id_document_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id", "owner_id", "dimension", "metric"],
            [
                "embedding_space.id",
                "embedding_space.owner_id",
                "embedding_space.dimension",
                "embedding_space.metric",
            ],
            name="search_vector_space_id_owner_id_dimension_metric_fkey",
        ),
        sa.CheckConstraint(
            "vector_dims(embedding) = dimension", name="search_vector_check"
        ),
        postgresql_partition_by="LIST (area)",
    )
    for area in ("personal", "knowledge", "infrastructure", "external", "self"):
        op.execute(
            f"CREATE TABLE search_vector_{area} PARTITION OF search_vector "
            f"FOR VALUES IN ('{area}')"
        )
    op.create_index(
        "search_vector_prefilter",
        "search_vector",
        ["owner_id", "area", "space_id", "document_id"],
    )
    op.create_index("search_vector_chunk", "search_vector", ["area", "chunk_id"])
    for dimension in (64, 768, 1024, 1536, 3072):
        op.execute(
            f"CREATE INDEX search_vector_cosine_{dimension} ON search_vector "
            f"USING hnsw ((embedding::halfvec({dimension})) halfvec_cosine_ops) "
            f"WHERE metric = 'cosine' AND dimension = {dimension}"
        )
    op.execute(
        """
        CREATE VIEW v_active_fts_candidates WITH (security_barrier = true) AS
        SELECT i.*, d.updated_at, d.expires_at, d.confidence, d.pinned,
               d.status, d.deleted_at, c.chunk_hash, c.token_estimate
        FROM knowledge_fts_index i
        JOIN knowledge_chunk c ON (c.area, c.id, c.owner_id, c.document_id) =
            (i.area, i.chunk_id, i.owner_id, i.document_id)
        JOIN knowledge_document d ON (d.id, d.owner_id, d.area) = (i.document_id, i.owner_id, i.area)
        WHERE d.status = 'active' AND d.deleted_at IS NULL AND d.fts_indexed_hash = d.content_hash
            AND i.scope_kind = d.scope_kind AND i.character_id IS NOT DISTINCT FROM d.character_id
        """
    )
    op.execute(
        """
        CREATE VIEW v_active_vector_candidates WITH (security_barrier = true) AS
        SELECT i.*, d.scope_kind, d.character_id, d.updated_at, d.expires_at, d.confidence, d.pinned,
               d.status, d.deleted_at, c.chunk_hash, c.token_estimate
        FROM search_vector i
        JOIN knowledge_chunk c ON (c.area, c.id, c.owner_id, c.document_id) =
            (i.area, i.chunk_id, i.owner_id, i.document_id)
        JOIN knowledge_document d ON (d.id, d.owner_id, d.area) = (i.document_id, i.owner_id, i.area)
        JOIN embedding_space s ON (s.id, s.owner_id) = (i.space_id, i.owner_id)
        WHERE d.status = 'active' AND d.deleted_at IS NULL AND s.state = 'active'
        """
    )
    op.drop_constraint(
        "deletion_tombstone_entity_type_check", "deletion_tombstone", type_="check"
    )
    op.create_check_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        "entity_type IN ('memory', 'conversation', 'message', 'character', "
        "'knowledge_document', 'knowledge_chunk', 'target')",
    )


def downgrade() -> None:
    op.execute("DROP VIEW v_active_vector_candidates")
    op.execute("DROP VIEW v_active_fts_candidates")
    op.drop_table("search_vector")
    op.drop_table("knowledge_fts_index")
    op.drop_table("knowledge_conflict_link")
    op.drop_table("knowledge_chunk")
    op.drop_table("knowledge_document_target")
    op.drop_table("knowledge_document")
    op.drop_table("embedding_space")
    op.drop_table("target_dependency")
    op.drop_table("target")
