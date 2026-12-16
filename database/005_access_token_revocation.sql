-- Revoke individual bearer tokens on logout.
CREATE TABLE IF NOT EXISTS vax_revoked_access_tokens (
    id BIGSERIAL PRIMARY KEY,
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    user_id UUID NOT NULL REFERENCES vax_users(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_vax_revoked_tokens_hash
    ON vax_revoked_access_tokens(token_hash);
CREATE INDEX IF NOT EXISTS idx_vax_revoked_tokens_expiry
    ON vax_revoked_access_tokens(expires_at);
-- The worker can now persist its explicit cancelled state.
ALTER TABLE vax_tasks DROP CONSTRAINT IF EXISTS vax_tasks_status_check;
ALTER TABLE vax_tasks ADD CONSTRAINT vax_tasks_status_check
    CHECK (status IN ('queued','scheduled','awaiting_approval','running','completed','failed','rejected','cancelled'));
