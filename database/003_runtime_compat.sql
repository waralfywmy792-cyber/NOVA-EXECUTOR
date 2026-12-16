-- Compatibility migration: database/001 creates the first task table before 002 adds account features.
-- Apply after 001_initial_schema.sql and 002_vax_core.sql.
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES vax_users(id) ON DELETE CASCADE;
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS risk_level TEXT NOT NULL DEFAULT 'low';
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS plan JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE vax_tasks
    ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;

ALTER TABLE vax_tasks DROP CONSTRAINT IF EXISTS vax_tasks_status_check;
ALTER TABLE vax_tasks
    ADD CONSTRAINT vax_tasks_status_check
    CHECK (status IN ('queued','scheduled','awaiting_approval','running','completed','failed','rejected'));

CREATE INDEX IF NOT EXISTS idx_vax_tasks_user_created
    ON vax_tasks(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_vax_tasks_worker_queue
    ON vax_tasks(status, created_at) WHERE status = 'scheduled';
CREATE INDEX IF NOT EXISTS idx_vax_approvals_task_decision
    ON vax_approvals(task_id, decision);
