# NOVA EXECUTOR — integration handoff
This repository contains application code and integration contracts. It does not mean external services are connected.

## Required external setup
1. Create a PostgreSQL database (Supabase is supported as a hosting option).
2. Apply SQL files in order: database/001_initial_schema.sql, then database/002_nova_core.sql.
3. Deploy the API container (Railway or another Docker host).
4. Set secrets in the hosting provider:
   - NOVA_ENVIRONMENT=production
   - NOVA_DATABASE_URL (PostgreSQL connection string)
   - NOVA_VAULT_ENCRYPTION_KEY (Fernet key generated securely outside the repository)
   - NOVA_AI_PROVIDER and provider credentials only after selecting a supported adapter.
5. Configure HTTPS, allowed origins, backups, log retention, and rate limits before public exposure.

## Security boundaries
- Never commit .env, API keys, passwords, database URLs, or encryption keys.
- Do not expose the database directly to the mobile client.
- Keep provider credentials server-side and encrypt stored values with NOVA VAULT.
- Require explicit approval for purchases, messages, publishing, deletion, account changes, and other external side effects.
- Run future execution workers in isolated containers with resource limits and deny-by-default network policy.

## Current implementation truth
- The current API accepts and stores task objects in process memory only.
- The planner and agent catalogue are deterministic scaffolding; autonomous agents are not enabled.
- The web interface is an API-connected prototype, not a released mobile app.
- Database schema and vault encryption primitives are prepared, but database persistence, authentication, provider calls, and worker execution still require implementation and tests.
