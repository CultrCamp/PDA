"""0024_integration_auth_and_cwd.sql

Revision ID: e4b8c2d6f9a1
Revises: d8f2b6a1c4e7
Create Date: 2026-12-25

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e4b8c2d6f9a1"
down_revision = "d8f2b6a1c4e7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # FR-11: STDIO working-directory restriction and MCP HTTP auth config.
    op.add_column("integration", sa.Column("cwd", sa.Text(), nullable=True))
    op.add_column(
        "integration",
        sa.Column(
            "auth_type",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'none'"),
        ),
    )
    op.add_column("integration", sa.Column("auth_header", sa.Text(), nullable=True))
    op.add_column(
        "integration", sa.Column("auth_query_param", sa.Text(), nullable=True)
    )
    op.add_column(
        "integration", sa.Column("oauth2_token_url", sa.Text(), nullable=True)
    )
    op.add_column(
        "integration", sa.Column("oauth2_client_id", sa.Text(), nullable=True)
    )
    op.add_column("integration", sa.Column("oauth2_scope", sa.Text(), nullable=True))
    op.create_check_constraint(
        "integration_auth_type_check",
        "integration",
        "auth_type IN ('none', 'bearer', 'oauth2', 'header', 'query')",
    )


def downgrade() -> None:
    op.drop_constraint("integration_auth_type_check", "integration", type_="check")
    op.drop_column("integration", "oauth2_scope")
    op.drop_column("integration", "oauth2_client_id")
    op.drop_column("integration", "oauth2_token_url")
    op.drop_column("integration", "auth_query_param")
    op.drop_column("integration", "auth_header")
    op.drop_column("integration", "auth_type")
    op.drop_column("integration", "cwd")
