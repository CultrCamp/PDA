BEGIN;

-- Phase 5 / FR-11, FR-16, FR-18 / ADR-021 / DATA_MODEL §2.5
-- Mail accounts, per-account R/W access, encrypted SMTP/IMAP credentials,
-- and the normalized recipient allowlist shared by every send path.

CREATE TABLE mail_account (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES owner(id),
    label text NOT NULL CHECK (length(label) > 0),
    mode text NOT NULL CHECK (mode IN ('smtp_imap', 'smtp', 'imap')),
    enabled boolean NOT NULL DEFAULT true,
    access_read boolean NOT NULL DEFAULT false,
    access_write boolean NOT NULL DEFAULT false,
    smtp_host text,
    smtp_port integer CHECK (smtp_port IS NULL OR (smtp_port > 0 AND smtp_port <= 65535)),
    smtp_tls boolean NOT NULL DEFAULT true,
    smtp_username_cipher bytea,
    smtp_username_key_version integer CHECK (smtp_username_key_version IS NULL OR smtp_username_key_version > 0),
    smtp_password_cipher bytea,
    smtp_password_key_version integer CHECK (smtp_password_key_version IS NULL OR smtp_password_key_version > 0),
    imap_host text,
    imap_port integer CHECK (imap_port IS NULL OR (imap_port > 0 AND imap_port <= 65535)),
    imap_tls boolean NOT NULL DEFAULT true,
    imap_username_cipher bytea,
    imap_username_key_version integer CHECK (imap_username_key_version IS NULL OR imap_username_key_version > 0),
    imap_password_cipher bytea,
    imap_password_key_version integer CHECK (imap_password_key_version IS NULL OR imap_password_key_version > 0),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    CHECK (mode <> 'smtp_imap' OR (smtp_host IS NOT NULL AND imap_host IS NOT NULL)),
    CHECK (mode <> 'smtp' OR smtp_host IS NOT NULL),
    CHECK (mode <> 'imap' OR imap_host IS NOT NULL),
    CHECK ((smtp_username_cipher IS NULL) = (smtp_username_key_version IS NULL)),
    CHECK ((smtp_password_cipher IS NULL) = (smtp_password_key_version IS NULL)),
    CHECK ((imap_username_cipher IS NULL) = (imap_username_key_version IS NULL)),
    CHECK ((imap_password_cipher IS NULL) = (imap_password_key_version IS NULL)),
    UNIQUE (owner_id, label),
    UNIQUE (id, owner_id)
);
CREATE INDEX mail_account_owner ON mail_account (owner_id, created_at, id);

CREATE TABLE mail_recipient_allowlist (
    owner_id uuid NOT NULL REFERENCES owner(id),
    address text NOT NULL CHECK (length(address) > 0 AND address = lower(address)),
    created_at timestamptz NOT NULL,
    PRIMARY KEY (owner_id, address)
);

INSERT INTO schema_version (version) VALUES (19);

COMMIT;
