-- Radar system: per-user alert thresholds and the radar event log.
CREATE TABLE IF NOT EXISTS nova_radar_thresholds (
    user_id UUID PRIMARY KEY REFERENCES nova_users(id) ON DELETE CASCADE,
    thresholds JSON NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS nova_radar_events (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    code VARCHAR(60) NOT NULL,
    severity VARCHAR(16) NOT NULL DEFAULT 'warning',
    message TEXT NOT NULL DEFAULT '',
    details JSON NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    acknowledged_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_nova_radar_events_user_created
    ON nova_radar_events (user_id, created_at DESC);
