# NOVA EXECUTOR roadmap and current implementation status

## Implemented and committed on nova-foundation
1. Backend foundation: FastAPI API, Docker image, health/readiness endpoints, GitHub Actions test workflow.
2. Persistence: SQLAlchemy models, SQLite development database, PostgreSQL/psycopg support, SQL compatibility migration 003, per-user task history.
3. Authentication baseline: registration/login, scrypt password hashes, expiring signed bearer tokens, task/user isolation.
4. Provider gateway: OpenAI-compatible chat-completions client, server-side provider configuration, authenticated chat route.
5. Agent analysis: model-backed BRAIN -> selected specialist -> SHADOW pipeline; results and audit events are persisted.
6. Human approval: high-impact tasks pause for a user decision; approval never triggers an external action.
7. NOVA VAULT baseline: per-user provider keys encrypted with Fernet; API responses expose metadata only.
8. Web workspace: login/register, task history, approval controls, agent-result display, installable PWA shell for Android/desktop browsers.
9. Basic verification: API, persistence, auth, approval, vault, PWA, and pipeline-route tests in GitHub Actions.

## Still required before the intended full product
1. Durable background worker queue, retries, cancellation, concurrency limits, and job recovery.
2. Real tool registry with per-tool permissions, least-privilege credentials, explicit user-scoped allowlists, and independent policy checks.
3. Isolated execution sandbox for code/commands; resource limits, filesystem isolation, and deny-by-default network access.
4. Browser automation and authorized integrations for booking, messaging, documents, and other external workflows.
5. Multi-agent task memory/conversation history and long-term user-controlled memory.
6. Production authentication: email verification, login/registration throttling, password reset, token revocation, and hardened sessions.
7. Vault key rotation, credential lifecycle controls, and provider usage limits.
8. Native Android/iOS clients (the current PWA is not a native app).
9. Observability, backups, load tests, security review, penetration tests, and verified production deployment.

Do not mark any remaining item complete based only on a file or interface stub. External services (Railway, Supabase, and the model provider) must be configured and verified separately. No production service has been deployed by this repository update.
