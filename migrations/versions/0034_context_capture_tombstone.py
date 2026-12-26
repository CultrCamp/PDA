"""0034_context_capture_tombstone.sql

Revision ID: e2c7a9d4f1b8
Revises: b6f1d9a3c8e2
Create Date: 2026-12-27

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e2c7a9d4f1b8"
down_revision = "b6f1d9a3c8e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #198: context captures are soft-deleted with deletion tombstones.
    op.drop_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        type_="check",
    )
    op.create_check_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        "entity_type IN ('memory', 'conversation', 'message', 'character', "
        "'knowledge_document', 'knowledge_chunk', 'target', 'context_capture')",
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM deletion_tombstone WHERE entity_type = 'context_capture'")
    )
    op.drop_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        type_="check",
    )
    op.create_check_constraint(
        "deletion_tombstone_entity_type_check",
        "deletion_tombstone",
        "entity_type IN ('memory', 'conversation', 'message', 'character', "
        "'knowledge_document', 'knowledge_chunk', 'target')",
    )
