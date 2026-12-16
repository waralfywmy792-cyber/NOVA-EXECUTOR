# External integration handoff

This repository contains application code and deployment templates only. Supabase, Railway, and AI provider accounts are not connected by these files.

## AI provider
Configure these variables in the server environment (Railway variables or a private local .env):
- NOVA_AI_PROVIDER=openai (or openai_compatible)
- NOVA_AI_API_KEY=<secret provider key>
- NOVA_AI_BASE_URL=https://api.openai.com/v1 (or the provider's compatible API base)
- NOVA_AI_MODEL=gpt-4o-mini (or a model enabled for the key)

The key must never be placed in web assets, mobile builds, GitHub source, or client-side environment variables. The API does not expose it. The /v1/chat endpoint is text-only and does not execute external actions.

## Database
Apply database/001_initial_schema.sql and database/002_nova_core.sql to the Supabase PostgreSQL database. The current task service is still in-memory; schema presence does not mean runtime persistence is connected. A database repository and migration runner are still required.

## Railway
Deploy the repository using the Dockerfile. Configure server-side environment variables, including NOVA_VAULT_ENCRYPTION_KEY generated securely for Fernet. Keep production secrets in Railway's private variable store. Health check: /health.

## Not production-ready
Authentication, authorization, persistent task storage, worker isolation, provider usage limits, rate limiting, full audit integration, and deployment verification are not complete. Do not expose the current build to untrusted users or connect it to accounts with sensitive privileges.
