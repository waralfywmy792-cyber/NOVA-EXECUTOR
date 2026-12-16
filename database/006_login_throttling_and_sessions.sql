-- Login throttling shared across workers, plus logout-from-all-devices.
ALTER TABLE nova_users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS nova_login_attempts (
    id BIGSERIAL PRIMARY KEY,
    email_hash VARCHAR(64) NOT NULL,
    ip_hash VARCHAR(64) NOT NULL,
    succeeded BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_nova_login_attempts_email
    ON nova_login_attempts (email_hash);
CREATE INDEX IF NOT EXISTS ix_nova_login_attempts_ip
    ON nova_login_attempts (ip_hash);
CREATE INDEX IF NOT EXISTS ix_nova_login_attempts_created
    ON nova_login_attempts (created_at);
