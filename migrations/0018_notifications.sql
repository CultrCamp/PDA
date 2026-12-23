BEGIN;

-- Phase 4 / FR-09, FR-13, FR-18 / ADR-004, ADR-007 / DATA_MODEL §2.6
-- Notification inbox, delivery history, and Web Push subscriptions.
-- Push payloads stay generic (notification id + severity + deep link);
-- summary text is fetched through authenticated API only.

CREATE TABLE notification (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    severity text NOT NULL CHECK (severity IN ('CRITICAL', 'HIGH', 'NORMAL', 'LOW', 'SILENT')),
    type text NOT NULL CHECK (length(type) > 0),
    source_ref text NOT NULL CHECK (length(source_ref) > 0),
    redacted_summary text NOT NULL CHECK (length(redacted_summary) > 0),
    dedup_key text NOT NULL CHECK (length(dedup_key) > 0),
    deep_link text CHECK (deep_link IS NULL OR (deep_link LIKE '/%' AND deep_link NOT LIKE '//%')),
    status text NOT NULL DEFAULT 'unread' CHECK (status IN ('unread', 'read', 'acked')),
    created_at timestamptz NOT NULL,
    read_at timestamptz,
    ack_at timestamptz,
    delivered_at timestamptz,
    renotify_count integer NOT NULL DEFAULT 0 CHECK (renotify_count >= 0),
    CHECK ((status = 'acked') = (ack_at IS NOT NULL)),
    CHECK (read_at IS NOT NULL OR status = 'unread'),
    UNIQUE (owner_id, dedup_key),
    UNIQUE (id, owner_id)
);
CREATE INDEX notification_inbox ON notification (owner_id, created_at DESC, id);
CREATE INDEX notification_unread ON notification (owner_id, created_at DESC) WHERE status <> 'acked';
CREATE INDEX notification_unacked_critical ON notification (owner_id, created_at)
    WHERE severity = 'CRITICAL' AND ack_at IS NULL;

CREATE TABLE notification_delivery (
    id uuid PRIMARY KEY,
    notification_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    channel text NOT NULL CHECK (channel IN ('inbox', 'push', 'smtp', 'webhook', 'mqtt')),
    destination_ref text,
    attempt integer NOT NULL DEFAULT 1 CHECK (attempt > 0),
    status text NOT NULL CHECK (status IN ('pending', 'sent', 'failed', 'timeout', 'rejected', 'deferred')),
    provider_id text,
    sent_at timestamptz,
    retry_at timestamptz,
    error_redacted text,
    CHECK ((status = 'sent') = (sent_at IS NOT NULL)),
    FOREIGN KEY (notification_id, owner_id) REFERENCES notification(id, owner_id) ON DELETE CASCADE
);
CREATE INDEX notification_delivery_notification ON notification_delivery (notification_id, owner_id, attempt);

CREATE TABLE push_subscription (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    device_id text NOT NULL CHECK (length(device_id) > 0),
    endpoint_cipher bytea NOT NULL,
    endpoint_key_version integer NOT NULL CHECK (endpoint_key_version > 0),
    key_cipher bytea NOT NULL,
    key_key_version integer NOT NULL CHECK (key_key_version > 0),
    endpoint_hash text NOT NULL CHECK (length(endpoint_hash) > 0),
    active boolean NOT NULL DEFAULT true,
    last_error text,
    failure_count integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    UNIQUE (owner_id, endpoint_hash),
    UNIQUE (id, owner_id)
);
-- One subscription per device; rotation replaces the previous endpoint.
CREATE UNIQUE INDEX push_subscription_device ON push_subscription (owner_id, device_id);
CREATE INDEX push_subscription_active ON push_subscription (owner_id) WHERE active;

-- Notification settings live in the existing settings table
-- (scope='notification', key='policy') with versioned expected_version updates.

INSERT INTO schema_version (version) VALUES (18);

COMMIT;
