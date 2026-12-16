-- Trial system: 10-minute sessions, automatic lock, activation.
-- Activation codes are stored hashed only, never in plain text.
CREATE TABLE IF NOT EXISTS nova_trial_sessions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    duration_seconds INTEGER NOT NULL DEFAULT 600,
    actions_limit INTEGER NOT NULL DEFAULT 50,
    actions_used INTEGER NOT NULL DEFAULT 0,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    locked_at TIMESTAMPTZ,
    activated_at TIMESTAMPTZ,
    activation_method VARCHAR(24) NOT NULL DEFAULT '',
    notified_warn_120 BOOLEAN NOT NULL DEFAULT FALSE,
    notified_warn_30 BOOLEAN NOT NULL DEFAULT FALSE,
    notified_locked BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_nova_trial_sessions_user_id
    ON nova_trial_sessions (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_trial_sessions_status
    ON nova_trial_sessions (status);

CREATE TABLE IF NOT EXISTS nova_trial_activations (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    code_hash VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'issued',
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_nova_trial_activations_user_id
    ON nova_trial_activations (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_trial_activations_code_hash
    ON nova_trial_activations (code_hash);
