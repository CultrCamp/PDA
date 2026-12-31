"""0044_mcp_prompts_resources.sql

Revision ID: a7d4c2e9f1b6
Revises: f2c8b6a4d9e1
Create Date: 2026-12-31

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a7d4c2e9f1b6"
down_revision = "f2c8b6a4d9e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 2026-12-31 MCP prompt and resource management spec:
    # store discovered MCP prompts, resources and resource templates per
    # integration so the manager can expose them to the model and management UI.
    op.create_table(
        "integration_prompt",
        sa.Column(
            "integration_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("integration.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "description", sa.Text(), nullable=False, server_default=sa.text("''")
        ),
        sa.Column(
            "arguments",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.CheckConstraint("length(name) > 0", name="integration_prompt_name_check"),
        sa.CheckConstraint(
            "jsonb_typeof(arguments) = 'array'",
            name="integration_prompt_arguments_check",
        ),
    )
    op.create_table(
        "integration_resource",
        sa.Column(
            "integration_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("integration.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("uri", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "description", sa.Text(), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("mime_type", sa.Text(), nullable=True),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.CheckConstraint("length(uri) > 0", name="integration_resource_uri_check"),
        sa.CheckConstraint("length(name) > 0", name="integration_resource_name_check"),
    )
    op.create_table(
        "integration_resource_template",
        sa.Column(
            "integration_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("integration.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("uri_template", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "description", sa.Text(), nullable=False, server_default=sa.text("''")
        ),
        sa.Column("mime_type", sa.Text(), nullable=True),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.CheckConstraint(
            "length(uri_template) > 0",
            name="integration_resource_template_uri_template_check",
        ),
        sa.CheckConstraint(
            "length(name) > 0",
            name="integration_resource_template_name_check",
        ),
    )


def downgrade() -> None:
    op.drop_table("integration_resource_template")
    op.drop_table("integration_resource")
    op.drop_table("integration_prompt")
