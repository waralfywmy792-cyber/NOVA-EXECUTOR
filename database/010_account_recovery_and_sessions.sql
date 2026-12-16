-- Password reset / email verification tokens and per-device sessions.
ALTER TABLE nova_users
    ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE nova_users
    ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS nova_user_sessions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    jti VARCHAR(64) NOT NULL UNIQUE,
    device_label VARCHAR(120) NOT NULL DEFAULT 'Unknown device',
    ip_hash VARCHAR(64) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_nova_user_sessions_user
    ON nova_user_sessions (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_user_sessions_expires
    ON nova_user_sessions (expires_at);

CREATE TABLE IF NOT EXISTS nova_account_tokens (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    purpose VARCHAR(24) NOT NULL,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_nova_account_tokens_user
    ON nova_account_tokens (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_account_tokens_purpose
    ON nova_account_tokens (purpose);
