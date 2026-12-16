-- VORX core: tracked composite pipeline requests.
-- The raw command/text is never stored, only its fingerprint.
CREATE TABLE IF NOT EXISTS nova_vorx_requests (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    command_fingerprint VARCHAR(64) NOT NULL DEFAULT '',
    systems JSONB NOT NULL DEFAULT '[]',
    steps JSONB NOT NULL DEFAULT '[]',
    step_results JSONB NOT NULL DEFAULT '[]',
    risk VARCHAR(16) NOT NULL DEFAULT 'low',
    status VARCHAR(24) NOT NULL DEFAULT 'running',
    approval_id UUID,
    summary_ar TEXT NOT NULL DEFAULT '',
    duration_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_nova_vorx_requests_user_id
    ON nova_vorx_requests (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_vorx_requests_status
    ON nova_vorx_requests (status);
