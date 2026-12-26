"""0033_notification_channels.sql

Revision ID: b6f1d9a3c8e2
Revises: a4d7e2c9f1b6
Create Date: 2026-12-26

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "b6f1d9a3c8e2"
down_revision = "a4d7e2c9f1b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # issue #21: notification channel configuration, delivery task queue, and
    # audit trail. Delivery status and notify worker heartbeat gain their new
    # terminal/role values.
    op.drop_constraint(
        "notification_delivery_status_check",
        "notification_delivery",
        type_="check",
    )
    op.create_check_constraint(
        "notification_delivery_status_check",
        "notification_delivery",
        "status IN ('pending', 'sent', 'failed', 'timeout', 'rejected', "
        "'deferred', 'unknown')",
    )
    op.drop_constraint("worker_heartbeat_role_check", "worker_heartbeat", type_="check")
    op.create_check_constraint(
        "worker_heartbeat_role_check",
        "worker_heartbeat",
        "role IN ('agent', 'notify')",
    )

    op.create_table(
        "notification_channel",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column(
            "enabled", sa.Boolean, nullable=False, server_default=sa.text("false")
        ),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("secret_cipher", sa.LargeBinary, nullable=True),
        sa.Column("secret_key_version", sa.Integer, nullable=True),
        sa.Column(
            "version", sa.BigInteger, nullable=False, server_default=sa.text("1")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "owner_id", "kind", name="notification_channel_owner_id_kind_key"
        ),
        sa.CheckConstraint(
            "kind IN ('smtp', 'webhook', 'mqtt')",
            name="notification_channel_kind_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(config) = 'object'",
            name="notification_channel_config_check",
        ),
        sa.CheckConstraint(
            "(secret_cipher IS NULL AND secret_key_version IS NULL) "
            "OR (secret_cipher IS NOT NULL AND secret_key_version IS NOT NULL "
            "AND secret_key_version > 0)",
            name="notification_channel_secret_check",
        ),
        sa.CheckConstraint("version > 0", name="notification_channel_version_check"),
    )

    op.create_table(
        "notification_delivery_task",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("notification_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.Text, nullable=False),
        sa.Column("destination_ref", sa.Text, nullable=False),
        sa.Column(
            "state", sa.Text, nullable=False, server_default=sa.text("'pending'")
        ),
        sa.Column(
            "attempt_count", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("max_attempts", sa.Integer, nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.Text, nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "lease_epoch", sa.BigInteger, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.Text, nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["notification_id", "owner_id"],
            ["notification.id", "notification.owner_id"],
            name="notification_delivery_task_notification_id_owner_id_fkey",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "owner_id",
            "notification_id",
            "channel",
            "destination_ref",
            name="notification_delivery_task_dedup_key",
        ),
        sa.CheckConstraint(
            "channel IN ('push', 'smtp', 'webhook', 'mqtt')",
            name="notification_delivery_task_channel_check",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'retry_wait', 'leased', 'sent', 'failed', 'unknown')",
            name="notification_delivery_task_state_check",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="notification_delivery_task_attempt_count_check",
        ),
        sa.CheckConstraint(
            "max_attempts >= 1",
            name="notification_delivery_task_max_attempts_check",
        ),
        sa.CheckConstraint(
            "lease_epoch >= 0",
            name="notification_delivery_task_lease_epoch_check",
        ),
        sa.CheckConstraint(
            "(state = 'leased') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)",
            name="notification_delivery_task_lease_check",
        ),
        sa.CheckConstraint(
            "state <> 'retry_wait' OR next_attempt_at IS NOT NULL",
            name="notification_delivery_task_next_attempt_check",
        ),
        sa.CheckConstraint(
            "(state = 'sent') = (sent_at IS NOT NULL)",
            name="notification_delivery_task_sent_at_check",
        ),
    )
    op.create_index(
        "notification_delivery_task_due",
        "notification_delivery_task",
        ["next_attempt_at", "created_at", "id"],
        postgresql_where=sa.text("state IN ('pending', 'retry_wait')"),
    )
    op.create_index(
        "notification_delivery_task_expired_lease",
        "notification_delivery_task",
        ["lease_until"],
        postgresql_where=sa.text("state = 'leased'"),
    )

    op.create_table(
        "notification_audit",
        sa.Column("event_id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("record", JSONB, nullable=False),
        sa.CheckConstraint(
            "record ? 'schema_version' AND record->>'schema_version' = '1'",
            name="notification_audit_record_check",
        ),
    )
    op.create_index(
        "notification_audit_owner_time",
        "notification_audit",
        ["owner_id", sa.text("occurred_at DESC")],
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM worker_heartbeat WHERE role = 'notify'"))
    op.execute(
        sa.text(
            "UPDATE notification_delivery SET status = 'failed' "
            "WHERE status = 'unknown'"
        )
    )
    op.drop_constraint("worker_heartbeat_role_check", "worker_heartbeat", type_="check")
    op.create_check_constraint(
        "worker_heartbeat_role_check", "worker_heartbeat", "role = 'agent'"
    )
    op.drop_constraint(
        "notification_delivery_status_check",
        "notification_delivery",
        type_="check",
    )
    op.create_check_constraint(
        "notification_delivery_status_check",
        "notification_delivery",
        "status IN ('pending', 'sent', 'failed', 'timeout', 'rejected', 'deferred')",
    )
    op.drop_index("notification_audit_owner_time", table_name="notification_audit")
    op.drop_table("notification_audit")
    op.drop_index(
        "notification_delivery_task_expired_lease",
        table_name="notification_delivery_task",
    )
    op.drop_index(
        "notification_delivery_task_due", table_name="notification_delivery_task"
    )
    op.drop_table("notification_delivery_task")
    op.drop_table("notification_channel")
