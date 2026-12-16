-- Revoke individual bearer tokens on logout.
CREATE TABLE IF NOT EXISTS nova_revoked_access_tokens (
    id BIGSERIAL PRIMARY KEY,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nova_revoked_tokens_hash
    ON nova_revoked_access_tokens(token_hash);
CREATE INDEX IF NOT EXISTS idx_nova_revoked_tokens_expiry
    ON nova_revoked_access_tokens(expires_at);
-- The worker can now persist its explicit cancelled state.
ALTER TABLE nova_tasks DROP CONSTRAINT IF EXISTS nova_tasks_status_check;
ALTER TABLE nova_tasks ADD CONSTRAINT nova_tasks_status_check
    CHECK (status IN ('queued','scheduled','awaiting_approval','running','completed','failed','rejected','cancelled'));
