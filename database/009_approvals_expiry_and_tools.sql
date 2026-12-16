-- Human approvals: expiry, decision reason, and high-risk tool calls.
ALTER TABLE vax_approvals ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES vax_users(id) ON DELETE CASCADE;
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'task';
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS tool_name VARCHAR(80);
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS tool_args JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT '';
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS decision_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE vax_approvals ADD COLUMN IF NOT EXISTS executed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS ix_vax_approvals_user ON vax_approvals (user_id);
CREATE INDEX IF NOT EXISTS ix_vax_approvals_decision ON vax_approvals (decision);
CREATE INDEX IF NOT EXISTS ix_vax_approvals_expires ON vax_approvals (expires_at);
