-- Encryption system: versioned per-user data-encryption keys.
-- wrapped_key is the DEK encrypted under the NOVA VAULT master key;
-- the raw DEK is never stored. Retired versions decrypt only,
-- revoked versions do neither.
CREATE TABLE IF NOT EXISTS nova_encryption_keys (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    label VARCHAR(80) NOT NULL DEFAULT 'default',
    version INTEGER NOT NULL DEFAULT 1,
    wrapped_key TEXT NOT NULL,
    fingerprint VARCHAR(64) NOT NULL DEFAULT '',
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    uses INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    rotated_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    last_used_at TIMESTAMPTZ,
    CONSTRAINT uq_nova_encryption_key_version
        UNIQUE (user_id, label, version)
);

CREATE INDEX IF NOT EXISTS ix_nova_encryption_keys_user_status
    ON nova_encryption_keys (user_id, status);
