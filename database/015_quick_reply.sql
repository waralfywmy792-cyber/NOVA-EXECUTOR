-- Quick Reply system: per-user stored reply templates.
-- Request text is never stored; only owner-authored templates and hit
-- counts live here.
CREATE TABLE IF NOT EXISTS nova_quick_reply_templates (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    slug VARCHAR(60) NOT NULL,
    intent VARCHAR(60) NOT NULL,
    language VARCHAR(2) NOT NULL DEFAULT 'ar',
    title VARCHAR(160) NOT NULL,
    body TEXT NOT NULL,
    keywords JSON NOT NULL DEFAULT '[]',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    hits INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_nova_quick_reply_user_slug UNIQUE (user_id, slug)
);

CREATE INDEX IF NOT EXISTS ix_nova_quick_reply_user_intent
    ON nova_quick_reply_templates (user_id, intent);
