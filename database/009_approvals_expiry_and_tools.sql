-- Human approvals: expiry, decision reason, and high-risk tool calls.
ALTER TABLE nova_approvals ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES nova_users(id) ON DELETE CASCADE;
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'task';
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS tool_name VARCHAR(80);
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS tool_args JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT '';
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS decision_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE nova_approvals ADD COLUMN IF NOT EXISTS executed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS ix_nova_approvals_user ON nova_approvals (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_approvals_decision ON nova_approvals (decision);
CREATE INDEX IF NOT EXISTS ix_nova_approvals_expires ON nova_approvals (expires_at);
