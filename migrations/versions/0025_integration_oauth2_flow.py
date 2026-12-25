"""0025_integration_oauth2_flow.sql

Revision ID: f5c9d3e7a1b2
Revises: e4b8c2d6f9a1
Create Date: 2026-12-25

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f5c9d3e7a1b2"
down_revision = "e4b8c2d6f9a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-11 / ADR-030: OAuth2 authorization code flow for MCP HTTP.
    op.add_column(
        "integration",
        sa.Column(
            "oauth2_flow",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'client_credentials'"),
        ),
    )
    op.add_column(
        "integration",
        sa.Column("oauth2_authorization_url", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "integration_oauth2_flow_check",
        "integration",
        "oauth2_flow IN ('client_credentials', 'authorization_code')",
    )


def downgrade() -> None:
    op.drop_constraint("integration_oauth2_flow_check", "integration", type_="check")
    op.drop_column("integration", "oauth2_authorization_url")
    op.drop_column("integration", "oauth2_flow")
