"""0009_provider_adapter_typecast.sql

Revision ID: b4702dc78cba
Revises: f5a3ba302cb4
Create Date: 2026-12-24

"""

from __future__ import annotations

from alembic import op

revision = "b4702dc78cba"
down_revision = "f5a3ba302cb4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Forward repair for databases that already recorded schema version 8 before
    # the TypeCast adapter constraint was consolidated into 0002_providers.sql.
    op.drop_constraint("provider_adapter_type_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_adapter_type_check",
        "provider",
        "adapter_type IN ('openai_compatible', 'typecast')",
    )


def downgrade() -> None:
    op.drop_constraint("provider_adapter_type_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_adapter_type_check",
        "provider",
        "adapter_type IN ('openai_compatible')",
    )
