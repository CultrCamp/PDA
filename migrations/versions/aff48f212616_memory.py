"""0013_memory.sql

Revision ID: aff48f212616
Revises: 88e14a5eed6c
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "aff48f212616"
down_revision = "88e14a5eed6c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Evidence-based long-term memory with explicit scope, provenance and tombstone.
    op.create_table(
        "memory",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("scope_kind", sa.Text, nullable=False),
        sa.Column(
            "character_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("character_bundle.id"),
            nullable=True,
        ),
        sa.Column("area", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("layer", sa.Text, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("normalized_content", sa.Text, nullable=False),
        sa.Column("fact_kind", sa.Text, nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("importance", sa.Float, nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pinned", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("current_revision_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("last_accessed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.BigInteger, nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "scope_kind IN ('owner_shared', 'character')", name="memory_scope_kind_check"
        ),
        sa.CheckConstraint(
            "area IN ('personal', 'knowledge', 'infrastructure', 'external', 'self')",
            name="memory_area_check",
        ),
        sa.CheckConstraint(
            "type IN ('short_term', 'episodic', 'semantic', 'procedural', 'relational', 'self')",
            name="memory_type_check",
        ),
        sa.CheckConstraint(
            "layer IN ('core', 'working', 'recent', 'long_term', 'archive')",
            name="memory_layer_check",
        ),
        sa.CheckConstraint("length(content) BETWEEN 1 AND 4000", name="memory_content_check"),
        sa.CheckConstraint(
            "length(normalized_content) >= 1", name="memory_normalized_content_check"
        ),
        sa.CheckConstraint(
            "fact_kind IN ('explicit', 'inferred', 'verified_external')",
            name="memory_fact_kind_check",
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name="memory_confidence_check"
        ),
        sa.CheckConstraint(
            "importance >= 0 AND importance <= 1", name="memory_importance_check"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'pending_review', 'archived', 'merged', 'deleted')",
            name="memory_status_check",
        ),
        sa.CheckConstraint("version > 0", name="memory_version_check"),
        sa.CheckConstraint(
            "(scope_kind = 'owner_shared') = (character_id IS NULL)", name="memory_check"
        ),
        sa.CheckConstraint(
            "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
            name="memory_check1",
        ),
        sa.CheckConstraint(
            "scope_kind = 'character' OR type NOT IN ('episodic', 'relational', 'self')",
            name="memory_check2",
        ),
        sa.CheckConstraint(
            "scope_kind = 'character' OR area <> 'self'", name="memory_check3"
        ),
    )
    op.create_index(
        "memory_owner_scope_status",
        "memory",
        ["owner_id", "scope_kind", "character_id", "area", "status"],
    )
    op.create_index(
        "memory_owner_updated",
        "memory",
        ["owner_id", sa.text("updated_at DESC"), "id"],
    )
    op.create_index(
        "memory_owner_normalized", "memory", ["owner_id", "normalized_content"]
    )
    op.create_table(
        "memory_revision",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "memory_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("memory.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parent_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("memory_revision.id"),
            nullable=True,
        ),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("fact_kind", sa.Text, nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "length(content) BETWEEN 1 AND 4000", name="memory_revision_content_check"
        ),
        sa.CheckConstraint(
            "fact_kind IN ('explicit', 'inferred', 'verified_external')",
            name="memory_revision_fact_kind_check",
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name="memory_revision_confidence_check"
        ),
        sa.CheckConstraint("length(reason) <= 500", name="memory_revision_reason_check"),
        sa.CheckConstraint(
            "actor IN ('user', 'memory_role', 'experience', 'neutral_calibration', 'system')",
            name="memory_revision_actor_check",
        ),
        sa.CheckConstraint(
            "valid_from IS NULL OR valid_to IS NULL OR valid_to >= valid_from",
            name="memory_revision_check",
        ),
    )
    op.create_index(
        "memory_revision_memory_created",
        "memory_revision",
        ["memory_id", "created_at", "id"],
    )
    op.create_table(
        "memory_source",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "memory_revision_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("memory_revision.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_kind", sa.Text, nullable=False),
        sa.Column(
            "source_character_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("character_bundle.id"),
            nullable=True,
        ),
        sa.Column("conversation_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("turn_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("ref_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("source_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("citation_label", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column(
            "source_deleted", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.CheckConstraint(
            "source_kind IN ('conversation', 'document', 'external', 'manual', 'system')",
            name="memory_source_source_kind_check",
        ),
        sa.CheckConstraint(
            "length(citation_label) <= 200", name="memory_source_citation_label_check"
        ),
    )
    op.create_index("memory_source_revision", "memory_source", ["memory_revision_id"])
    op.create_table(
        "memory_link",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column(
            "from_memory_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("memory.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "to_memory_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("memory.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "from_memory_id",
            "to_memory_id",
            "kind",
            name="memory_link_from_memory_id_to_memory_id_kind_key",
        ),
        sa.CheckConstraint(
            "kind IN ('contradicts', 'merges', 'supersedes', 'related')",
            name="memory_link_kind_check",
        ),
    )
    op.create_index("memory_link_from", "memory_link", ["owner_id", "from_memory_id"])
    op.create_index("memory_link_to", "memory_link", ["owner_id", "to_memory_id"])
    op.create_table(
        "deletion_tombstone",
        sa.Column("entity_type", sa.Text, nullable=False),
        sa.Column("entity_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("scope_kind", sa.Text, nullable=False),
        sa.Column("version", sa.BigInteger, nullable=False),
        sa.Column(
            "propagation_state", sa.Text, nullable=False, server_default=sa.text("'pending'")
        ),
        sa.PrimaryKeyConstraint("entity_type", "entity_id"),
        sa.CheckConstraint(
            "entity_type IN ('memory')", name="deletion_tombstone_entity_type_check"
        ),
        sa.CheckConstraint(
            "scope_kind IN ('owner_shared', 'character')",
            name="deletion_tombstone_scope_kind_check",
        ),
        sa.CheckConstraint("version > 0", name="deletion_tombstone_version_check"),
        sa.CheckConstraint(
            "propagation_state IN ('pending', 'propagated')",
            name="deletion_tombstone_propagation_state_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("deletion_tombstone")
    op.drop_table("memory_link")
    op.drop_table("memory_source")
    op.drop_table("memory_revision")
    op.drop_table("memory")
