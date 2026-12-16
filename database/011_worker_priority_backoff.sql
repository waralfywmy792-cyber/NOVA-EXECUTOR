-- Stronger worker queue: priority, attempts, staged progress, retry backoff.
ALTER TABLE nova_tasks ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 0;
ALTER TABLE nova_tasks ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE nova_tasks ADD COLUMN IF NOT EXISTS progress INTEGER NOT NULL DEFAULT 0;
ALTER TABLE nova_tasks ADD COLUMN IF NOT EXISTS stage VARCHAR(40) NOT NULL DEFAULT '';
ALTER TABLE nova_tasks ADD COLUMN IF NOT EXISTS available_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS ix_nova_tasks_queue
    ON nova_tasks (status, priority DESC, created_at ASC);
