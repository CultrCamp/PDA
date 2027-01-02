"""0050_usage_ledger_units.sql

Revision ID: a7c3e9f1d2b4
Revises: b6e2f4a8c1d3
Create Date: 2027-01-02

Issue #41: complete the usage ledger billing-unit contract (FR-23, DATA_MODEL
2.1). Each ledger row records the pricing version in effect, the billing unit
(``tokens`` or ``audio_seconds``), the measured/estimated audio quantity, and
the UTC period bucket. ``usage_policy.metric`` also accepts ``audio_seconds``
so speech providers can be limited by audio duration.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a7c3e9f1d2b4"
down_revision = "b6e2f4a8c1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_ledger",
        sa.Column("pricing_version", sa.Integer(), nullable=True),
    )
    op.add_column(
        "usage_ledger",
        sa.Column(
            "unit",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'tokens'"),
        ),
    )
    op.add_column(
        "usage_ledger",
        sa.Column("audio_seconds", sa.Double(), nullable=True),
    )
    op.add_column(
        "usage_ledger",
        sa.Column("period_utc", sa.Date(), nullable=True),
    )
    op.execute(
        "UPDATE usage_ledger SET period_utc = "
        "(occurred_at AT TIME ZONE 'UTC')::date WHERE period_utc IS NULL"
    )
    op.alter_column(
        "usage_ledger",
        "period_utc",
        existing_type=sa.Date(),
        nullable=False,
    )
    op.create_check_constraint(
        "usage_ledger_unit_check",
        "usage_ledger",
        "unit IN ('tokens', 'audio_seconds')",
    )
    op.create_check_constraint(
        "usage_ledger_audio_seconds_check",
        "usage_ledger",
        "audio_seconds IS NULL OR audio_seconds >= 0",
    )
    op.drop_constraint("usage_policy_metric_check", "usage_policy", type_="check")
    op.create_check_constraint(
        "usage_policy_metric_check",
        "usage_policy",
        "metric IN ('requests', 'tokens', 'cost', 'audio_seconds')",
    )


def downgrade() -> None:
    op.drop_constraint("usage_policy_metric_check", "usage_policy", type_="check")
    # Audio thresholds cannot be represented in the older metric domain; keep
    # the row valid for the restored check constraint instead of dropping it.
    op.execute(
        "UPDATE usage_policy SET metric = 'requests' "
        "WHERE metric = 'audio_seconds'"
    )
    op.create_check_constraint(
        "usage_policy_metric_check",
        "usage_policy",
        "metric IN ('requests', 'tokens', 'cost')",
    )
    op.drop_constraint(
        "usage_ledger_audio_seconds_check", "usage_ledger", type_="check"
    )
    op.drop_constraint("usage_ledger_unit_check", "usage_ledger", type_="check")
    op.drop_column("usage_ledger", "period_utc")
    op.drop_column("usage_ledger", "audio_seconds")
    op.drop_column("usage_ledger", "unit")
    op.drop_column("usage_ledger", "pricing_version")
