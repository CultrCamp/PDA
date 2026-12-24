"""0012_character_model_id_format.sql

Revision ID: 88e14a5eed6c
Revises: 7958c19dd168
Create Date: 2026-12-24

"""

from __future__ import annotations

from alembic import op

revision = "88e14a5eed6c"
down_revision = "7958c19dd168"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Live2D model catalog is owned by the web client/assets. Persist a safe
    # opaque model identifier instead of duplicating the catalog as a DB allowlist.
    op.drop_constraint("character_bundle_model_id_check", "character_bundle", type_="check")
    op.create_check_constraint(
        "character_bundle_model_id_check",
        "character_bundle",
        "model_id ~ '^[a-z0-9][a-z0-9-]{0,63}$'",
    )


def downgrade() -> None:
    op.drop_constraint("character_bundle_model_id_check", "character_bundle", type_="check")
    op.create_check_constraint(
        "character_bundle_model_id_check",
        "character_bundle",
        "model_id IN ('hanaka-haru', 'iruka')",
    )
