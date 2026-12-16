-- NOVA VAULT rotation and revocation state.
ALTER TABLE nova_vault_secrets
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE nova_vault_secrets
    ADD COLUMN IF NOT EXISTS rotated_at TIMESTAMPTZ;
ALTER TABLE nova_vault_secrets
    ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ;
