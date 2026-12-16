# NOVA EXECUTOR integration handoff

The repository contains application code and deployment templates; it does not itself connect external accounts or provision cloud resources.

## Railway
Deploy from the nova-foundation branch using the Dockerfile. Configure private variables:
- NOVA_AUTH_SECRET: cryptographically random value, at least 32 characters.
- NOVA_DATABASE_URL: PostgreSQL connection string for Supabase or another PostgreSQL service.
- NOVA_AI_PROVIDER=openai
- NOVA_AI_API_KEY: optional server-level provider key, stored only in Railway's private variables.
- NOVA_AI_BASE_URL and NOVA_AI_MODEL as appropriate.
- NOVA_VAULT_ENCRYPTION_KEY: valid Fernet key generated securely and stored only on the server.

Set a persistent volume if using SQLite. The /ready endpoint checks database connectivity.

## Supabase
Use the PostgreSQL connection string from Supabase as NOVA_DATABASE_URL. If applying SQL manually, run database/001_initial_schema.sql, database/002_nova_core.sql, then database/003_runtime_compat.sql in order. Runtime SQLAlchemy metadata creates missing tables on startup but does not alter existing tables; migrations are required for an existing database. Restrict credentials and network access appropriately.

## AI provider and NOVA VAULT
The OpenAI-compatible gateway calls /chat/completions server-side. Users may save their provider credential using the authenticated /v1/vault/secrets endpoint. The credential is encrypted with NOVA_VAULT_ENCRYPTION_KEY and is never returned by list/create APIs. A server-level NOVA_AI_API_KEY can be used as fallback. Chat requires authentication and does not execute external actions.

## Important remaining launch work
- Email verification, throttling, password reset, token revocation and hardened session management.
- Production-grade migration tooling and backups.
- Autonomous worker queue, sandboxed executor, browser controls, tool allowlists, and independent policy enforcement.
- Full audit coverage, rate limits, monitoring, incident response, and penetration testing.
- Native Android/iOS application and production UX.
- Actual deployment and end-to-end verification.

This is not a production-ready public service. Approval records are consent records only and do not trigger execution. Never commit secrets.
