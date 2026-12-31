"""0020_mcp_integrations.sql

Revision ID: 9f2a1c4b7d10
Revises: 6d80da5e79c0
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "9f2a1c4b7d10"
down_revision = "6d80da5e79c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Phase 5 / FR-11 / ADR-016 / DATA_MODEL 2.5
    # Single MCP manager with per-integration widget capability and cached
    # widget templates/guidelines. One owner-scoped registry for both plain
    # and widget MCPs.
    op.create_table(
        "integration",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False, server_default=sa.text("'user'")),
        sa.Column("endpoint", sa.Text, nullable=True),
        sa.Column("command", sa.Text, nullable=True),
        sa.Column("args", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("secret_ref", sa.Text, nullable=True),
        sa.Column(
            "enabled", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "widget_enabled",
            sa.Boolean,
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "config_schema",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("server_fingerprint", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", "label", name="integration_owner_id_label_key"),
        sa.UniqueConstraint("id", "owner_id", name="integration_id_owner_id_key"),
        sa.CheckConstraint("length(label) > 0", name="integration_label_check"),
        sa.CheckConstraint(
            "kind IN ('mcp_stdio', 'mcp_http', 'native')",
            name="integration_kind_check",
        ),
        sa.CheckConstraint(
            "source IN ('user', 'bundled')", name="integration_source_check"
        ),
        sa.CheckConstraint(
            "kind <> 'mcp_http' OR endpoint IS NOT NULL",
            name="integration_http_endpoint_check",
        ),
        sa.CheckConstraint(
            "kind <> 'mcp_stdio' OR command IS NOT NULL",
            name="integration_stdio_command_check",
        ),
    )
    op.create_index(
        "integration_owner",
        "integration",
        ["owner_id", "created_at", "id"],
    )
    op.create_table(
        "integration_tool",
        sa.Column(
            "integration_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("integration.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("description", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("schema_hash", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column(
            "enabled", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.CheckConstraint("length(name) > 0", name="integration_tool_name_check"),
    )
    op.create_table(
        "widget_registry",
        sa.Column(
            "integration_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("integration.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("widget_id", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("template_or_guideline", sa.Text, nullable=False),
        sa.Column("template_hash", sa.Text, nullable=False),
        sa.Column(
            "params_schema",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "placement", sa.Text, nullable=False, server_default=sa.text("'inline'")
        ),
        sa.Column(
            "enabled", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.CheckConstraint(
            "length(widget_id) > 0", name="widget_registry_widget_id_check"
        ),
        sa.CheckConstraint("version > 0", name="widget_registry_version_check"),
        sa.CheckConstraint(
            "mode IN ('template', 'guideline')", name="widget_registry_mode_check"
        ),
        sa.CheckConstraint(
            "placement IN ('inline', 'screen')",
            name="widget_registry_placement_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("widget_registry")
    op.drop_table("integration_tool")
    op.drop_index("integration_owner", table_name="integration")
    op.drop_table("integration")
