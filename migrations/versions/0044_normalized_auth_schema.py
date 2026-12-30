"""0044_normalized_auth_schema.sql

Revision ID: c4a9e2f7b1d6
Revises: f2c8b6a4d9e1
Create Date: 2026-12-31

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c4a9e2f7b1d6"
down_revision = "f2c8b6a4d9e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Issue #462: normalized authentication schema (ADR-036). Existing
    # auth_state JSONB remains untouched as the compatibility aggregate.
    op.add_column("owner", sa.Column("display_name", sa.Text(), nullable=True))
    op.add_column(
        "owner",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.add_column(
        "auth_audit",
        sa.Column("device_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "auth_audit",
        sa.Column("credential_id", sa.Text(), nullable=True),
    )
    op.add_column(
        "auth_audit",
        sa.Column("key_id", sa.Text(), nullable=True),
    )
    op.add_column(
        "auth_audit",
        sa.Column("assurance_level", sa.SmallInteger(), nullable=True),
    )
    op.add_column(
        "auth_audit",
        sa.Column("reason", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "auth_audit_assurance_level_check",
        "auth_audit",
        "assurance_level IS NULL OR assurance_level BETWEEN 0 AND 2",
    )

    op.create_table(
        "passkey_credential",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("credential_id", sa.Text(), nullable=False),
        sa.Column("public_key", postgresql.BYTEA(), nullable=False),
        sa.Column("aaguid", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "transports",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "sign_count",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "flags",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("backup_eligible", sa.Boolean(), nullable=True),
        sa.Column("backup_state", sa.Boolean(), nullable=True),
        sa.Column(
            "label",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'Passkey'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "credential_id", name="passkey_credential_credential_id_key"
        ),
        sa.CheckConstraint(
            "sign_count >= 0", name="passkey_credential_sign_count_check"
        ),
        sa.CheckConstraint(
            "length(label) BETWEEN 1 AND 80",
            name="passkey_credential_label_check",
        ),
        sa.CheckConstraint(
            "revoked_reason IS NULL OR revoked_at IS NOT NULL",
            name="passkey_credential_revoked_reason_check",
        ),
    )
    op.create_index(
        "passkey_credential_owner",
        "passkey_credential",
        ["owner_id"],
    )
    op.create_index(
        "passkey_credential_owner_active",
        "passkey_credential",
        ["owner_id"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "device",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("client_type", sa.Text(), nullable=False),
        sa.Column(
            "assurance_level",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "trust_state",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("trust_established_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trust_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_proof_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "capabilities",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 120", name="device_name_check"),
        sa.CheckConstraint(
            "assurance_level BETWEEN 0 AND 2",
            name="device_assurance_level_check",
        ),
        sa.CheckConstraint(
            "trust_state IN ('pending', 'trusted', 'expired', 'revoked')",
            name="device_trust_state_check",
        ),
        sa.CheckConstraint(
            "trust_established_at IS NULL OR trust_expires_at IS NULL "
            "OR trust_expires_at > trust_established_at",
            name="device_trust_expiry_check",
        ),
        sa.CheckConstraint(
            "(trust_state = 'revoked') = (revoked_at IS NOT NULL)",
            name="device_revoked_state_check",
        ),
        sa.CheckConstraint(
            "revoked_reason IS NULL OR revoked_at IS NOT NULL",
            name="device_revoked_reason_check",
        ),
        sa.CheckConstraint("version >= 1", name="device_version_check"),
    )
    op.create_index("device_owner", "device", ["owner_id"])
    op.create_index("device_owner_trust_state", "device", ["owner_id", "trust_state"])

    op.create_table(
        "device_key",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "device_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("device.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("key_id", sa.Text(), nullable=False),
        sa.Column("public_key_jwk", postgresql.JSONB(), nullable=False),
        sa.Column(
            "algorithm",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'ES256'"),
        ),
        sa.Column(
            "protection",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'unknown'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "rotated_from_key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("device_key.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.UniqueConstraint("key_id", name="device_key_key_id_key"),
        sa.CheckConstraint(
            "protection IN ('software_non_extractable', 'browser_managed', "
            "'hardware_backed', 'unknown')",
            name="device_key_protection_check",
        ),
        sa.CheckConstraint(
            "rotated_from_key_id IS NULL OR rotated_from_key_id <> id",
            name="device_key_rotated_from_not_self_check",
        ),
        sa.CheckConstraint(
            "revoked_reason IS NULL OR revoked_at IS NOT NULL",
            name="device_key_revoked_reason_check",
        ),
    )
    op.create_index("device_key_device", "device_key", ["device_id"])
    op.create_index(
        "device_key_device_active",
        "device_key",
        ["device_id"],
        postgresql_where=sa.text("revoked_at IS NULL AND retired_at IS NULL"),
    )

    op.create_table(
        "auth_session",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "device_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("device.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "initial_credential_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("passkey_credential.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("auth_method", sa.Text(), nullable=False),
        sa.Column(
            "binding_level",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "issued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_proof_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "absolute_expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.Column(
            "recovery",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.CheckConstraint(
            "auth_method IN ('passkey', 'oidc', 'device_renewal', 'recovery')",
            name="auth_session_auth_method_check",
        ),
        sa.CheckConstraint(
            "binding_level BETWEEN 0 AND 2",
            name="auth_session_binding_level_check",
        ),
        sa.CheckConstraint(
            "absolute_expires_at > issued_at",
            name="auth_session_absolute_expires_check",
        ),
        sa.CheckConstraint(
            "revoked_reason IS NULL OR revoked_at IS NOT NULL",
            name="auth_session_revoked_reason_check",
        ),
        sa.CheckConstraint(
            "binding_level = 0 OR device_id IS NOT NULL",
            name="auth_session_binding_device_check",
        ),
        sa.CheckConstraint(
            "NOT recovery OR binding_level = 0",
            name="auth_session_recovery_binding_check",
        ),
        sa.CheckConstraint("version >= 1", name="auth_session_version_check"),
    )
    op.create_index(
        "auth_session_owner_issued",
        "auth_session",
        ["owner_id", sa.text("issued_at DESC")],
    )
    op.create_index(
        "auth_session_device",
        "auth_session",
        ["device_id"],
        postgresql_where=sa.text("device_id IS NOT NULL"),
    )
    op.create_index(
        "auth_session_initial_credential",
        "auth_session",
        ["initial_credential_id"],
        postgresql_where=sa.text("initial_credential_id IS NOT NULL"),
    )
    op.create_index(
        "auth_session_active_expiry",
        "auth_session",
        ["absolute_expires_at"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "session_token",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("auth_session.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("csrf_hash", sa.Text(), nullable=False),
        sa.Column(
            "issued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="session_token_token_hash_key"),
        sa.CheckConstraint(
            "(retired_at IS NULL) = (grace_expires_at IS NULL)",
            name="session_token_grace_pair_check",
        ),
        sa.CheckConstraint(
            "grace_expires_at IS NULL OR grace_expires_at > retired_at",
            name="session_token_grace_expiry_check",
        ),
    )
    op.create_index("session_token_session", "session_token", ["session_id"])
    op.create_index(
        "session_token_current_unique",
        "session_token",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL"),
    )

    op.create_table(
        "auth_challenge",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("challenge_hash", sa.Text(), nullable=False),
        sa.Column(
            "state",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("binding_type", sa.Text(), nullable=False),
        sa.Column("binding_id", sa.Text(), nullable=False),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("auth_session.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "device_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("device.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("action_hash", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("challenge_hash", name="auth_challenge_challenge_hash_key"),
        sa.CheckConstraint(
            "purpose IN ('setup', 'login', 'register', 'reauth', "
            "'device_register', 'device_proof', 'device_key_rotate', "
            "'recovery', 'connection_ticket')",
            name="auth_challenge_purpose_check",
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name="auth_challenge_expires_check"
        ),
    )
    op.create_index("auth_challenge_expires_at", "auth_challenge", ["expires_at"])
    op.create_index(
        "auth_challenge_session",
        "auth_challenge",
        ["session_id"],
        postgresql_where=sa.text("session_id IS NOT NULL"),
    )
    op.create_index(
        "auth_challenge_device",
        "auth_challenge",
        ["device_id"],
        postgresql_where=sa.text("device_id IS NOT NULL"),
    )

    op.create_table(
        "recovery_code",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("owner.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "generation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("salt", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("generation >= 1", name="recovery_code_generation_check"),
        sa.CheckConstraint(
            "expires_at > created_at", name="recovery_code_expires_check"
        ),
        sa.CheckConstraint(
            "used_at IS NULL OR revoked_at IS NULL",
            name="recovery_code_terminal_state_check",
        ),
    )
    op.create_index(
        "recovery_code_owner_generation",
        "recovery_code",
        ["owner_id", "generation"],
    )
    op.create_index(
        "recovery_code_active",
        "recovery_code",
        ["owner_id", "expires_at"],
        postgresql_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
    )

    op.create_table(
        "setup_token",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("setup_token_expires_at", "setup_token", ["expires_at"])

    op.create_table(
        "auth_attempt",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
        ),
        sa.Column("bucket_hash", sa.Text(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "auth_attempt_bucket_time",
        "auth_attempt",
        ["bucket_hash", "occurred_at"],
    )
    op.create_index("auth_attempt_occurred_at", "auth_attempt", ["occurred_at"])

    op.create_table(
        "auth_revocation",
        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
        ),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("trace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.CheckConstraint(
            "entity_type IN ('passkey_credential', 'device', 'device_key', "
            "'auth_session', 'session_token', 'auth_challenge', "
            "'recovery_code')",
            name="auth_revocation_entity_type_check",
        ),
        sa.CheckConstraint("length(reason) > 0", name="auth_revocation_reason_check"),
        sa.CheckConstraint("length(actor) > 0", name="auth_revocation_actor_check"),
    )
    op.create_index(
        "auth_revocation_entity",
        "auth_revocation",
        ["entity_type", "entity_id"],
    )
    op.create_index("auth_revocation_revoked_at", "auth_revocation", ["revoked_at"])
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON auth_revocation FROM PUBLIC")

    op.create_table(
        "auth_meta",
        sa.Column(
            "singleton",
            sa.Boolean(),
            primary_key=True,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "schema_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "revocation_high_water",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("restore_guard_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("singleton", name="auth_meta_singleton_check"),
        sa.CheckConstraint(
            "schema_version >= 1", name="auth_meta_schema_version_check"
        ),
        sa.CheckConstraint(
            "revocation_high_water >= 0",
            name="auth_meta_revocation_high_water_check",
        ),
    )
    op.execute(
        "INSERT INTO auth_meta (singleton, schema_version, revocation_high_water) "
        "VALUES (true, 1, 0) ON CONFLICT (singleton) DO NOTHING"
    )


def downgrade() -> None:
    op.drop_table("auth_meta")
    op.drop_table("auth_revocation")
    op.drop_table("auth_attempt")
    op.drop_table("setup_token")
    op.drop_table("recovery_code")
    op.drop_table("auth_challenge")
    op.drop_table("session_token")
    op.drop_table("auth_session")
    op.drop_table("device_key")
    op.drop_table("device")
    op.drop_table("passkey_credential")

    op.drop_constraint("auth_audit_assurance_level_check", "auth_audit", type_="check")
    op.drop_column("auth_audit", "reason")
    op.drop_column("auth_audit", "assurance_level")
    op.drop_column("auth_audit", "key_id")
    op.drop_column("auth_audit", "credential_id")
    op.drop_column("auth_audit", "device_id")

    op.drop_column("owner", "updated_at")
    op.drop_column("owner", "display_name")
