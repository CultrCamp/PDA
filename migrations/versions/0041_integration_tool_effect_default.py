"""0041_integration_tool_effect_default.sql

Revision ID: a7c3e9d1f5b8
Revises: c4e8b2a6f1d3
Create Date: 2026-12-29

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a7c3e9d1f5b8"
down_revision = "c4e8b2a6f1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #401: align the DB default with IntegrationTool.effect default.
    # Existing rows keep their stored classification so bundled read-only tools
    # are not rewritten; user tools still fail closed in classify_tool_effect.
    op.alter_column(
        "integration_tool",
        "effect",
        server_default=sa.text("'server_write'"),
    )


def downgrade() -> None:
    op.alter_column(
        "integration_tool",
        "effect",
        server_default=sa.text("'server_read'"),
    )
