"""0043_mcp_tool_schema_widget_match.sql

Revision ID: f2c8b6a4d9e1
Revises: e5b1d7f3a9c2
Create Date: 2026-12-29

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f2c8b6a4d9e1"
down_revision = "e5b1d7f3a9c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 2026-12-29 MCP schema validation and neutral model widget matching spec:
    # store discovered tool schemas and bind neutral-generated widgets 1:1 to
    # their tools. Existing rows keep NULL schemas (not offered until refresh)
    # and origin='mcp' (existing MCP-declared widget behavior).
    # Widget support is determined automatically on registration/update, so
    # the manual widget_enabled capability flag is removed.
    op.drop_column("integration", "widget_enabled")
    op.add_column(
        "integration_tool",
        sa.Column("input_schema", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "integration_tool",
        sa.Column("output_schema", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "widget_registry",
        sa.Column("tool_name", sa.Text(), nullable=True),
    )
    op.add_column(
        "widget_registry",
        sa.Column(
            "origin",
            sa.Text,
            nullable=False,
            server_default=sa.text("'mcp'"),
        ),
    )
    op.add_column(
        "widget_registry",
        sa.Column(
            "schema_fingerprint",
            sa.Text,
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.create_check_constraint(
        "widget_registry_origin_check",
        "widget_registry",
        "origin IN ('mcp', 'neutral')",
    )
    op.create_check_constraint(
        "widget_registry_tool_name_check",
        "widget_registry",
        "tool_name IS NULL OR length(tool_name) > 0",
    )
    op.create_check_constraint(
        "widget_registry_origin_tool_check",
        "widget_registry",
        "(origin = 'neutral' AND tool_name IS NOT NULL AND mode = 'template') "
        "OR (origin = 'mcp' AND tool_name IS NULL)",
    )
    op.create_unique_constraint(
        "widget_registry_integration_tool_key",
        "widget_registry",
        ["integration_id", "tool_name"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "widget_registry_integration_tool_key",
        "widget_registry",
        type_="unique",
    )
    op.drop_constraint(
        "widget_registry_origin_tool_check",
        "widget_registry",
        type_="check",
    )
    op.drop_constraint(
        "widget_registry_tool_name_check",
        "widget_registry",
        type_="check",
    )
    op.drop_constraint(
        "widget_registry_origin_check",
        "widget_registry",
        type_="check",
    )
    op.drop_column("widget_registry", "schema_fingerprint")
    op.drop_column("widget_registry", "origin")
    op.drop_column("widget_registry", "tool_name")
    op.drop_column("integration_tool", "output_schema")
    op.drop_column("integration_tool", "input_schema")
    op.add_column(
        "integration",
        sa.Column(
            "widget_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
