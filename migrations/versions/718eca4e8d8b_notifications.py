"""0018_notifications.sql

Revision ID: 718eca4e8d8b
Revises: 6e19d47974b1
Create Date: 2026-12-24

"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "718eca4e8d8b"
down_revision = "6e19d47974b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Phase 4 / FR-09, FR-13, FR-18 / ADR-004, ADR-007 / DATA_MODEL 2.6
    # Notification inbox, delivery history, and Web Push subscriptions.
    # Push payloads stay generic (notification id + severity + deep link);
    # summary text is fetched through authenticated API only.
    op.create_table(
        "notification",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("source_ref", sa.Text, nullable=False),
        sa.Column("redacted_summary", sa.Text, nullable=False),
        sa.Column("dedup_key", sa.Text, nullable=False),
        sa.Column("deep_link", sa.Text, nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'unread'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ack_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "renotify_count", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.UniqueConstraint(
            "owner_id", "dedup_key", name="notification_owner_id_dedup_key_key"
        ),
        sa.UniqueConstraint("id", "owner_id", name="notification_id_owner_id_key"),
        sa.CheckConstraint(
            "severity IN ('CRITICAL', 'HIGH', 'NORMAL', 'LOW', 'SILENT')",
            name="notification_severity_check",
        ),
        sa.CheckConstraint("length(type) > 0", name="notification_type_check"),
        sa.CheckConstraint("length(source_ref) > 0", name="notification_source_ref_check"),
        sa.CheckConstraint(
            "length(redacted_summary) > 0", name="notification_redacted_summary_check"
        ),
        sa.CheckConstraint("length(dedup_key) > 0", name="notification_dedup_key_check"),
        sa.CheckConstraint(
            "deep_link IS NULL OR (deep_link LIKE '/%' AND deep_link NOT LIKE '//%')",
            name="notification_deep_link_check",
        ),
        sa.CheckConstraint(
            "status IN ('unread', 'read', 'acked')", name="notification_status_check"
        ),
        sa.CheckConstraint("renotify_count >= 0", name="notification_renotify_count_check"),
        sa.CheckConstraint(
            "(status = 'acked') = (ack_at IS NOT NULL)", name="notification_check"
        ),
        sa.CheckConstraint(
            "read_at IS NOT NULL OR status = 'unread'", name="notification_check1"
        ),
    )
    op.create_index(
        "notification_inbox",
        "notification",
        ["owner_id", sa.text("created_at DESC"), "id"],
    )
    op.create_index(
        "notification_unread",
        "notification",
        ["owner_id", sa.text("created_at DESC")],
        postgresql_where=sa.text("status <> 'acked'"),
    )
    op.create_index(
        "notification_unacked_critical",
        "notification",
        ["owner_id", "created_at"],
        postgresql_where=sa.text("severity = 'CRITICAL' AND ack_at IS NULL"),
    )
    op.create_table(
        "notification_delivery",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("notification_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.Text, nullable=False),
        sa.Column("destination_ref", sa.Text, nullable=True),
        sa.Column("attempt", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("provider_id", sa.Text, nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_redacted", sa.Text, nullable=True),
        sa.ForeignKeyConstraint(
            ["notification_id", "owner_id"],
            ["notification.id", "notification.owner_id"],
            name="notification_delivery_notification_id_owner_id_fkey",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "channel IN ('inbox', 'push', 'smtp', 'webhook', 'mqtt')",
            name="notification_delivery_channel_check",
        ),
        sa.CheckConstraint("attempt > 0", name="notification_delivery_attempt_check"),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'timeout', 'rejected', 'deferred')",
            name="notification_delivery_status_check",
        ),
        sa.CheckConstraint(
            "(status = 'sent') = (sent_at IS NOT NULL)",
            name="notification_delivery_check",
        ),
    )
    op.create_index(
        "notification_delivery_notification",
        "notification_delivery",
        ["notification_id", "owner_id", "attempt"],
    )
    op.create_table(
        "push_subscription",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("owner.id"),
            nullable=False,
        ),
        sa.Column("device_id", sa.Text, nullable=False),
        sa.Column("endpoint_cipher", sa.LargeBinary, nullable=False),
        sa.Column("endpoint_key_version", sa.Integer, nullable=False),
        sa.Column("key_cipher", sa.LargeBinary, nullable=False),
        sa.Column("key_key_version", sa.Integer, nullable=False),
        sa.Column("endpoint_hash", sa.Text, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column(
            "failure_count", sa.Integer, nullable=False, server_default=sa.text("0")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_id", "endpoint_hash", name="push_subscription_owner_id_endpoint_hash_key"
        ),
        sa.UniqueConstraint("id", "owner_id", name="push_subscription_id_owner_id_key"),
        sa.CheckConstraint("length(device_id) > 0", name="push_subscription_device_id_check"),
        sa.CheckConstraint(
            "endpoint_key_version > 0", name="push_subscription_endpoint_key_version_check"
        ),
        sa.CheckConstraint(
            "key_key_version > 0", name="push_subscription_key_key_version_check"
        ),
        sa.CheckConstraint(
            "length(endpoint_hash) > 0", name="push_subscription_endpoint_hash_check"
        ),
        sa.CheckConstraint(
            "failure_count >= 0", name="push_subscription_failure_count_check"
        ),
    )
    op.create_index(
        "push_subscription_device",
        "push_subscription",
        ["owner_id", "device_id"],
        unique=True,
    )
    op.create_index(
        "push_subscription_active",
        "push_subscription",
        ["owner_id"],
        postgresql_where=sa.text("active"),
    )


def downgrade() -> None:
    op.drop_table("push_subscription")
    op.drop_table("notification_delivery")
    op.drop_table("notification")
