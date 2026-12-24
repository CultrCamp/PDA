"""0022_provider_decision_types.sql

Revision ID: c7e1a4f2b9d3
Revises: b3f1c2d4e5a6
Create Date: 2026-12-25

"""

from __future__ import annotations

from alembic import op

revision = "c7e1a4f2b9d3"
down_revision = "b3f1c2d4e5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADR-022 follow-up: decision model providers are registered through the
    # unified provider registry as their own capability and adapter types.
    op.drop_constraint("provider_adapter_type_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_adapter_type_check",
        "provider",
        "adapter_type IN ('openai_compatible', 'typecast', "
        "'rest_decisions_v1', 'typesafe_systemone_v1')",
    )
    op.drop_constraint("provider_kind_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_kind_check",
        "provider",
        "kind IN ('llm', 'stt', 'tts', 'embedding', 'vision', 'decision')",
    )
    op.drop_constraint("provider_capabilities_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_capabilities_check",
        "provider",
        "cardinality(capabilities) >= 1 AND capabilities <@ "
        "ARRAY['llm', 'stt', 'tts', 'embedding', 'vision', 'decision']::text[]",
    )


def downgrade() -> None:
    op.drop_constraint("provider_capabilities_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_capabilities_check",
        "provider",
        "cardinality(capabilities) >= 1 AND capabilities <@ "
        "ARRAY['llm', 'stt', 'tts', 'embedding', 'vision']::text[]",
    )
    op.drop_constraint("provider_kind_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_kind_check",
        "provider",
        "kind IN ('llm', 'stt', 'tts', 'embedding', 'vision')",
    )
    op.drop_constraint("provider_adapter_type_check", "provider", type_="check")
    op.create_check_constraint(
        "provider_adapter_type_check",
        "provider",
        "adapter_type IN ('openai_compatible', 'typecast')",
    )
