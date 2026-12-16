-- NOVA Stealth: per-user privacy policy (redacted values are never stored).
CREATE TABLE IF NOT EXISTS nova_stealth_policies (
    user_id UUID PRIMARY KEY REFERENCES nova_users(id) ON DELETE CASCADE,
    policy JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
