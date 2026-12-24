"""0023_integration_tool_effect.sql

Revision ID: d8f2b6a1c4e7
Revises: c7e1a4f2b9d3
Create Date: 2026-12-25

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d8f2b6a1c4e7"
down_revision = "c7e1a4f2b9d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-11: persist discovered tool effect classification for policy/catalog.
    op.add_column(
        "integration_tool",
        sa.Column(
            "effect",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'server_read'"),
        ),
    )
    op.create_check_constraint(
        "integration_tool_effect_check",
        "integration_tool",
        "length(effect) > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "integration_tool_effect_check", "integration_tool", type_="check"
    )
    op.drop_column("integration_tool", "effect")
