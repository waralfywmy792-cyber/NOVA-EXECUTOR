# NOVA EXECUTOR integration handoff

The repository contains application code and deployment templates; it does not itself connect external accounts or provision cloud resources.

## Railway
Deploy the web/API service from the nova-foundation branch using Dockerfile and railway.json. Create a second Railway service from the same repository/branch and select railway.worker.json (Dockerfile.worker) for the worker. Both services must share the same private environment variables and database.

Configure:
- NOVA_AUTH_SECRET: cryptographically random value, at least 32 characters.
- NOVA_DATABASE_URL: PostgreSQL connection string for Supabase or another PostgreSQL service.
- NOVA_AI_PROVIDER=openai
- NOVA_AI_API_KEY: optional server-level provider key, stored only in Railway's private variables.
- NOVA_AI_BASE_URL and NOVA_AI_MODEL as appropriate.
- NOVA_VAULT_ENCRYPTION_KEY: valid Fernet key generated securely and stored only on the server.
- NOVA_WORKER_POLL_SECONDS=3
- NOVA_WORKER_STALE_MINUTES=20
- NOVA_INTEGRATION_ALLOWED_HOSTS: comma-separated exact hosts and/or `*.example.com` wildcards for the read-only browser agent and `http_get` tool. Empty (the default) disables all outbound fetching. Wildcards cover subdomains at any depth, never the apex.
- NOVA_INTEGRATION_TIMEOUT_SECONDS=10 and NOVA_INTEGRATION_MAX_RESPONSE_BYTES=262144: hard caps on outbound requests.

Set a persistent volume if using SQLite. Point liveness probes at `/health` (process only, no database) and readiness/load-balancer checks at `/ready` (real database check with latency; HTTP 503 when the database is unreachable, plus secret-free configuration booleans and a `degraded` list for missing optional providers). Never use `/ready` as the liveness probe. The worker container intentionally has no HTTP healthcheck because it is a background process.

## Supabase
Use the PostgreSQL connection string from Supabase as NOVA_DATABASE_URL. If applying SQL manually, run database/001_initial_schema.sql, database/002_nova_core.sql, database/003_runtime_compat.sql, then database/004_chat_memory.sql in order. Runtime SQLAlchemy metadata creates missing tables on startup but does not alter existing tables; migrations are required for an existing database. Restrict credentials and network access appropriately.

## AI provider and NOVA VAULT
The OpenAI-compatible gateway calls /chat/completions server-side. Users may save their provider credential using the authenticated /v1/vault/secrets endpoint. The credential is encrypted with NOVA_VAULT_ENCRYPTION_KEY and is never returned by list/create APIs. A server-level NOVA_AI_API_KEY can be used as fallback. Chat requires authentication and persists conversation messages per user. Chat and task analysis do not execute external actions.

## Worker behavior
POST /v1/tasks/{task_id}/run atomically places an eligible task in the database-backed scheduled queue. The worker claims tasks atomically, records status/audit events, and re-queues tasks left running beyond NOVA_WORKER_STALE_MINUTES after a restart. The worker performs model analysis only; it has no browser, shell, payment, messaging, or other external-action tools.

## Important remaining launch work
- Email verification, throttling, password reset, token revocation and hardened session management.
- Production-grade migration tooling and backups.
- Worker retries, cancellation, progress reporting, dead-letter handling, and multi-worker load testing.
- Sandboxed executor, browser controls, tool allowlists, and independent policy enforcement.
- External task integrations (booking, messaging, file workflows) with least-privilege permissions.
- Vault key rotation and credential lifecycle controls.
- Native Android/iOS clients (the current PWA is installable but not native).
- Observability, load testing, security review, penetration tests, and verified production deployment.

This is not a production-ready public service. Approval records are consent records only and do not trigger external actions. Never commit secrets.

## Outbound integrations and the browser agent

All outbound HTTP goes through one SSRF-hardened layer. Before enabling it
in any environment, decide the allowlist deliberately: list the exact
public hosts the owner wants read, prefer exact hosts over wildcards, and
remember a wildcard never covers the apex. Requests are HTTPS-only on port
443, redirects are refused (request the final URL), credentials are never
attached, and a host must resolve only to public addresses — private,
loopback, link-local/metadata, CGNAT, documentation, IPv4-mapped, 6to4,
Teredo and NAT64 answers are refused even for allowlisted names, so a
host whose DNS later points inward stops working instead of becoming an
SSRF hole. Every fetch still needs a human approval and then runs exactly
once; `POST /v1/browser/validate` pre-flights a URL without fetching, and
`GET /v1/browser/policy` reports limits and the allowlist count without
naming hosts.

Verify after configuring: sign in, open Browser Agent, confirm the policy
line shows the expected allowlisted-host count, use "Check URL first" on
an allowlisted and a non-allowlisted URL, then request approval for the
allowlisted page and execute it once from Approvals. Check `/ready` for
`integration_allowlist_empty` under `degraded` if the panel says reading
is switched off.
