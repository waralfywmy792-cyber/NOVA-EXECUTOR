-- NOVA EXECUTOR core schema (PostgreSQL). Apply after 001_initial_schema.sql.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS nova_users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Upgrade the baseline task table created by 001 instead of relying on
-- CREATE TABLE IF NOT EXISTS (which does not add missing columns).
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES nova_users(id) ON DELETE CASCADE,
    ADD COLUMN IF NOT EXISTS risk_level TEXT NOT NULL DEFAULT 'low',
    ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS plan JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE nova_tasks DROP CONSTRAINT IF EXISTS nova_tasks_status_check;
ALTER TABLE nova_tasks
    ADD CONSTRAINT nova_tasks_status_check
    CHECK (status IN ('queued', 'pending_approval', 'running', 'completed', 'failed', 'rejected'));

ALTER TABLE nova_tasks DROP CONSTRAINT IF EXISTS nova_tasks_risk_level_check;
ALTER TABLE nova_tasks
    ADD CONSTRAINT nova_tasks_risk_level_check
    CHECK (risk_level IN ('low', 'medium', 'high', 'critical'));

CREATE TABLE IF NOT EXISTS nova_vault_secrets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    label TEXT NOT NULL,
    encrypted_value TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(user_id, provider, label)
);

CREATE TABLE IF NOT EXISTS nova_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id UUID NOT NULL REFERENCES nova_tasks(id) ON DELETE CASCADE,
    decision TEXT NOT NULL DEFAULT 'pending'
        CHECK (decision IN ('pending', 'approved', 'rejected')),
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS nova_audit_events (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES nova_users(id) ON DELETE SET NULL,
    task_id UUID REFERENCES nova_tasks(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nova_tasks_user_created ON nova_tasks(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_nova_audit_created ON nova_audit_events(created_at DESC);
