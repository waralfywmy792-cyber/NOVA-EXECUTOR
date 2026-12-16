# NOVA EXECUTOR

NOVA EXECUTOR is an in-development, human-controlled AI task platform. It is not yet a production autonomous agent and must not be used to perform sensitive external actions.

## Implemented
- FastAPI backend and responsive web command-center prototype with account sign-in/registration and task history.
- OpenAI-compatible server-side AI chat gateway at POST /v1/chat.
- SQLite development persistence and PostgreSQL support through SQLAlchemy + psycopg.
- Account registration/login, scrypt password hashes, signed expiring bearer tokens.
- Per-user task isolation, task history, audit events, and human approval records.
- High-impact requests pause for approval; approval records consent only and never executes tasks.
- Three-stage model-backed NOVA analysis pipeline (BRAIN, selected specialist, SHADOW) with persisted results.
- Per-user encrypted provider-key storage through NOVA VAULT. Secret values are never returned by API responses.
- Deterministic specialist routing preview and 10-role agent catalogue.
- Docker image and GitHub Actions test workflow.

## Local setup
Requires Python 3.11+.
1. Copy .env.example to .env.
2. Generate random secrets and set NOVA_AUTH_SECRET (at least 32 characters) and NOVA_VAULT_ENCRYPTION_KEY (a valid Fernet key).
3. For local development, use NOVA_DATABASE_URL=sqlite:///./nova.db. For production, use a managed PostgreSQL URL and backups.
4. Install: pip install -e ".[dev]"
5. Set NOVA_AI_PROVIDER=openai and configure either NOVA_AI_API_KEY on the server or save a per-user provider key through /v1/vault/secrets.
6. Start: uvicorn nova_api.main:app --host 0.0.0.0 --port 8000
7. Open / for the dashboard, /docs for API documentation, and /ready for database readiness.

## API quick start
- POST /v1/auth/register with email and a password of at least 12 characters.
- POST /v1/auth/login to obtain a bearer token.
- Use Authorization: Bearer <token> for /v1/tasks, /v1/approvals, /v1/vault/secrets, and /v1/chat.
- POST /v1/tasks/{task_id}/run starts a three-stage AI analysis (BRAIN, one specialist, SHADOW) and saves results. It does not execute external actions.
- POST /v1/chat accepts a messages array. AI credentials remain server-side.
- POST /v1/vault/secrets stores an encrypted provider key; GET lists metadata only; DELETE removes it.

## Security and deployment notes
Registration is currently open. Before public launch, add email verification, registration throttling, login rate limits, password reset, token revocation, stronger session controls, CSRF protections for browser sessions, and abuse monitoring. Store NOVA_AUTH_SECRET, NOVA_AI_API_KEY, database credentials, and NOVA_VAULT_ENCRYPTION_KEY only in the server's private environment. Back up PostgreSQL and use persistent storage if running SQLite.

The analysis pipeline is model-backed but has no external tools, autonomous browser, isolated command executor, payment/messaging integrations, or native Android/iOS application. Approval records are consent records only and do not authorize any actual operation by a worker. The initial text classifier is not a security boundary. Do not expose this service publicly with sensitive privileges until the remaining controls and a security review are complete.
