-- In-app notifications and per-user preferences.
CREATE TABLE IF NOT EXISTS vax_notifications (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES vax_users(id) ON DELETE CASCADE,
    kind VARCHAR(24) NOT NULL DEFAULT 'info',
    title VARCHAR(160) NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_vax_notifications_user_created
    ON vax_notifications (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS vax_user_preferences (
    user_id UUID PRIMARY KEY REFERENCES vax_users(id) ON DELETE CASCADE,
    values JSON NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
