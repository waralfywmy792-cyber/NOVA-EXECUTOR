-- VAX Stealth: per-user privacy policy (redacted values are never stored).
CREATE TABLE IF NOT EXISTS vax_stealth_policies (
    user_id UUID PRIMARY KEY REFERENCES vax_users(id) ON DELETE CASCADE,
    policy JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
