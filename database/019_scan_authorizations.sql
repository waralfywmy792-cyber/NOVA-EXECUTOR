-- Real-mode scan gate: a written permission record is required before
-- any real-company scan. Training-lab scans do not use this table.
CREATE TABLE IF NOT EXISTS nova_scan_authorizations (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES nova_users(id) ON DELETE CASCADE,
    company_name VARCHAR(160) NOT NULL,
    target VARCHAR(320) NOT NULL,
    written_permission_reference VARCHAR(320) NOT NULL,
    scope TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    valid_from TIMESTAMPTZ NOT NULL,
    valid_until TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_nova_scan_authorizations_user_id
    ON nova_scan_authorizations (user_id);
CREATE INDEX IF NOT EXISTS ix_nova_scan_authorizations_target
    ON nova_scan_authorizations (target);
CREATE INDEX IF NOT EXISTS ix_nova_scan_authorizations_status
    ON nova_scan_authorizations (status);
