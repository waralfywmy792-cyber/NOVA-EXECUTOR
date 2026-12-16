-- Long-term per-user memory and multi-agent dispatch tracking.
CREATE TABLE IF NOT EXISTS vax_memory_entries (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES vax_users(id) ON DELETE CASCADE,
    title VARCHAR(160) NOT NULL,
    content TEXT NOT NULL,
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    importance INTEGER NOT NULL DEFAULT 3,
    pinned BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_vax_memory_user ON vax_memory_entries (user_id);
CREATE INDEX IF NOT EXISTS ix_vax_memory_updated ON vax_memory_entries (updated_at);

CREATE TABLE IF NOT EXISTS vax_agent_assignments (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES vax_users(id) ON DELETE CASCADE,
    instruction TEXT NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'running',
    steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_vax_assignments_user ON vax_agent_assignments (user_id);
CREATE INDEX IF NOT EXISTS ix_vax_assignments_status ON vax_agent_assignments (status);
