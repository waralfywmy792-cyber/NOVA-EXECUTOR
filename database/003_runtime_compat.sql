-- Compatibility migration: database/001 creates the first task table before 002 adds account features.
-- Apply after 001_initial_schema.sql and 002_nova_core.sql.
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES nova_users(id) ON DELETE CASCADE;
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS risk_level TEXT NOT NULL DEFAULT 'low';
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS plan JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE nova_tasks
    ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;

ALTER TABLE nova_tasks DROP CONSTRAINT IF EXISTS nova_tasks_status_check;
ALTER TABLE nova_tasks
    ADD CONSTRAINT nova_tasks_status_check
    CHECK (status IN ('queued','scheduled','awaiting_approval','running','completed','failed','rejected'));

CREATE INDEX IF NOT EXISTS idx_nova_tasks_user_created
    ON nova_tasks(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_nova_tasks_worker_queue
    ON nova_tasks(status, created_at) WHERE status = 'scheduled';
CREATE INDEX IF NOT EXISTS idx_nova_approvals_task_decision
    ON nova_approvals(task_id, decision);
