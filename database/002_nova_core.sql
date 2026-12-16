-- NOVA EXECUTOR core schema (PostgreSQL). Apply after configuring a database.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE TABLE IF NOT EXISTS nova_users (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), email TEXT UNIQUE NOT NULL,
 password_hash TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nova_tasks (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), user_id UUID REFERENCES nova_users(id) ON DELETE CASCADE,
 instruction TEXT NOT NULL CHECK (char_length(instruction) BETWEEN 1 AND 4000),
 status TEXT NOT NULL DEFAULT 'queued', risk_level TEXT NOT NULL DEFAULT 'low',
 requires_approval BOOLEAN NOT NULL DEFAULT FALSE, plan JSONB NOT NULL DEFAULT '{}'::jsonb,
 result JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nova_vault_secrets (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
 provider TEXT NOT NULL, label TEXT NOT NULL, encrypted_value TEXT NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 UNIQUE(user_id, provider, label)
);
CREATE TABLE IF NOT EXISTS nova_approvals (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), task_id UUID NOT NULL REFERENCES nova_tasks(id) ON DELETE CASCADE,
 decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending','approved','rejected')),
 decided_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nova_audit_events (
 id BIGSERIAL PRIMARY KEY, user_id UUID REFERENCES nova_users(id) ON DELETE SET NULL,
 task_id UUID REFERENCES nova_tasks(id) ON DELETE SET NULL, event_type TEXT NOT NULL,
 details JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nova_tasks_user_created ON nova_tasks(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_nova_audit_created ON nova_audit_events(created_at DESC);
