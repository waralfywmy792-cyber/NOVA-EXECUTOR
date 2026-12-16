# NOVA EXECUTOR

NOVA EXECUTOR is an in-development, human-controlled AI task platform. It is not yet a production autonomous agent and must not be used to perform sensitive external actions.

## Implemented
- FastAPI backend and responsive web workspace with account sign-in/registration, AI conversation, task history, approvals, agent directory, and NOVA VAULT controls.
- Installable progressive web app shell for Android and desktop browsers.
- OpenAI-compatible server-side AI gateway for chat and task analysis.
- SQLite development persistence and PostgreSQL support through SQLAlchemy + psycopg.
- Account registration/login, scrypt password hashes, signed expiring bearer tokens, and per-user access isolation.
- Persistent per-user tasks, approvals, audit events, and chat conversation history.
- Database-backed worker queue with atomic task claiming, stale-job recovery, and a separate worker process.
- Three-stage model-backed NOVA analysis pipeline (BRAIN, selected specialist, SHADOW) with persisted results.
- Per-user encrypted provider-key storage through NOVA VAULT. Secret values are never returned by API responses.
- Docker images for web/API and worker, Railway configuration, and GitHub Actions tests.
- Login throttling, logout-all, session/device management, password reset and email verification (delivery needs a configured email provider).
- NOVA VAULT rotation and revocation; revoked keys stop being used immediately.
- Tool Registry with per-tool permissions/risk; high-risk tools need human approval and run exactly once.
- Isolated sandbox for safe Python snippets, long-term per-user memory, and multi-agent dispatch with step tracking.
- Read-only browser agent: approved, allowlisted HTTPS pages only, returning title/text/links. See docs/API.md.
- Stronger worker queue: priorities, exponential retry backoff in the database, staged progress, cancellation, stale recovery.

## Local setup
Requires Python 3.11+.
1. Copy .env.example to .env.
2. Generate secrets:
   - Auth secret: python -c "import secrets; print(secrets.token_urlsafe(48))"
   - Fernet key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
3. Set NOVA_AUTH_SECRET and NOVA_VAULT_ENCRYPTION_KEY in the server environment.
4. For local development, use NOVA_DATABASE_URL=sqlite:///./nova.db. For production, use a managed PostgreSQL URL and backups.
5. Install: pip install -e ".[dev]"
6. Set NOVA_AI_PROVIDER=openai and configure either NOVA_AI_API_KEY on the server or save a per-user provider key through /v1/vault/secrets.
7. Start the API: uvicorn nova_api.main:app --host 0.0.0.0 --port 8000
8. Start the worker in a second process: python -m nova_api.worker
9. Open / for the workspace, /docs for API documentation, and /ready for database readiness.

## API quick start
- POST /v1/auth/register with email and a password of at least 12 characters.
- POST /v1/auth/login to obtain a bearer token.
- Use Authorization: Bearer <token> for /v1/tasks, /v1/approvals, /v1/vault/secrets, /v1/chat, and /v1/conversations.
- POST /v1/tasks/{task_id}/run schedules an approved task for the background worker. The worker performs analysis only.
- POST /v1/chat accepts the latest user message and an optional conversation_id. Chat history is persisted per user.
- GET /v1/conversations lists saved chats; GET /v1/conversations/{id}/messages reads one; DELETE removes one.
- POST /v1/vault/secrets stores an encrypted provider key; GET lists metadata only; DELETE removes it.
- Full endpoint reference: docs/API.md (also /docs in the running app).
- Browser agent: set NOVA_INTEGRATION_ALLOWED_HOSTS, then POST /v1/browser/fetch creates an approval; approve and execute once.

## Deployment notes
Deploy the web/API service with railway.json and Dockerfile. Create a second Railway service from the same repository/branch and select railway.worker.json (Dockerfile.worker). Both services must share the same NOVA_DATABASE_URL and private secrets. Keep a persistent volume if using SQLite; PostgreSQL is recommended for multiple services.

## Security and remaining work
Registration is currently open. Before public launch, add email verification, registration throttling, login rate limits, password reset, token revocation, stronger session controls, CSRF protections for browser sessions, and abuse monitoring. Store NOVA_AUTH_SECRET, NOVA_AI_API_KEY, database credentials, and NOVA_VAULT_ENCRYPTION_KEY only in the server's private environment. Back up PostgreSQL and use persistent storage if running SQLite.

The worker pipeline is model-backed but has no external tools, autonomous browser, isolated command executor, payment/messaging integrations, or native Android/iOS application. Approval records are consent records only and do not authorize any actual operation by a worker. The initial text classifier is not a security boundary. Do not expose this service publicly with sensitive privileges until the remaining controls and a security review are complete.
