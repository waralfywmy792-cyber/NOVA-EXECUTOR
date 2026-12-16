# NOVA EXECUTOR roadmap and current implementation status

## Implemented and committed on nova-foundation
1. FastAPI backend, Docker image, health/readiness endpoints, and GitHub Actions tests.
2. SQLAlchemy persistence with SQLite development support and PostgreSQL/psycopg support.
3. Account registration/login, salted scrypt password hashes, signed expiring bearer tokens, and per-user access isolation.
4. Persistent per-user tasks, approvals, audit events, and chat conversation history.
5. OpenAI-compatible provider gateway with server-side credentials and encrypted per-user provider keys in NOVA VAULT.
6. Model-backed BRAIN -> selected specialist -> SHADOW task-analysis pipeline with persisted results.
7. High-impact approval workflow; approvals record consent but never execute an external action.
8. Web workspace with login, AI conversation, chat history, task history, approval controls, agent directory, and vault management.
9. Installable PWA shell for Android/desktop browsers.
10. Tests covering API auth, persistence, task isolation, approvals, encrypted vault storage, conversation memory, provider gateway, agent pipeline, and PWA routes.

## Still required before the intended full product
1. Durable background worker queue, retries, cancellation, concurrency limits, and job recovery.
2. Real tool registry with per-tool permissions, user-scoped allowlists, and independent policy enforcement.
3. Isolated execution sandbox for code/commands; resource limits, filesystem isolation, and deny-by-default network access.
4. Authorized browser automation and external integrations for booking, messaging, documents, and other workflows.
5. Long-term semantic memory and user-controlled retention beyond the current saved conversation history.
6. Production authentication: email verification, registration/login throttling, password reset, token revocation, and hardened sessions.
7. Vault key rotation, credential lifecycle controls, and provider usage limits.
8. Native Android/iOS clients (the current PWA is not a native app).
9. Observability, backups, load tests, security review, penetration tests, and verified production deployment.

Do not mark any remaining item complete based only on a file or interface stub. External services (Railway, Supabase, and the model provider) must be configured and verified separately. No production service has been deployed by this repository update.
