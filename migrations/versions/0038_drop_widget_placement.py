"""0038_drop_widget_placement.sql

Revision ID: c7a9e2d4f6b1
Revises: b8e4f1a6c2d9
Create Date: 2026-12-27

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c7a9e2d4f6b1"
down_revision = "b8e4f1a6c2d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # issue #297 / ADR-038: widgets render only in WidgetRail, so the stored
    # placement concept and its inline/screen check constraints are removed.
    op.drop_constraint(
        "widget_instance_placement_check",
        "widget_instance",
        type_="check",
    )
    op.drop_column("widget_instance", "placement")
    op.drop_constraint(
        "widget_registry_placement_check",
        "widget_registry",
        type_="check",
    )
    op.drop_column("widget_registry", "placement")


def downgrade() -> None:
    op.add_column(
        "widget_instance",
        sa.Column(
            "placement",
            sa.Text,
            nullable=False,
            server_default=sa.text("'inline'"),
        ),
    )
    op.create_check_constraint(
        "widget_instance_placement_check",
        "widget_instance",
        "placement IN ('inline', 'screen')",
    )
    op.add_column(
        "widget_registry",
        sa.Column(
            "placement",
            sa.Text,
            nullable=False,
            server_default=sa.text("'inline'"),
        ),
    )
    op.create_check_constraint(
        "widget_registry_placement_check",
        "widget_registry",
        "placement IN ('inline', 'screen')",
    )
