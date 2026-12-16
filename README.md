# NOVA EXECUTOR

NOVA EXECUTOR is an in-development, human-controlled AI task platform. It is not yet a production autonomous agent and must not be used to perform sensitive external actions.

## Implemented
- FastAPI backend and responsive web workspace with account sign-in/registration, AI conversation, task history, approvals, agent directory, and NOVA VAULT controls.
- Installable progressive web app shell for Android and desktop browsers.
- OpenAI-compatible server-side AI gateway for chat and task analysis.
- SQLite development persistence and PostgreSQL support through SQLAlchemy + psycopg.
- Account registration/login, scrypt password hashes, signed expiring bearer tokens.
- Per-user task isolation, task history, audit events, and human approval records.
- Persistent, user-scoped chat conversations; server history is used instead of trusting client-supplied previous messages.
- Three-stage model-backed NOVA analysis pipeline (BRAIN, selected specialist, SHADOW) with persisted results.
- Per-user encrypted provider-key storage through NOVA VAULT. Secret values are never returned by API responses.
- Docker image, Railway deployment configuration, and GitHub Actions tests.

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
7. Start: uvicorn nova_api.main:app --host 0.0.0.0 --port 8000
8. Open / for the workspace, /docs for API documentation, and /ready for database readiness.

## API quick start
- POST /v1/auth/register with email and a password of at least 12 characters.
- POST /v1/auth/login to obtain a bearer token.
- Use Authorization: Bearer <token> for /v1/tasks, /v1/approvals, /v1/vault/secrets, /v1/chat, and /v1/conversations.
- POST /v1/tasks/{task_id}/run starts a three-stage AI analysis (BRAIN, one specialist, SHADOW) and saves results. It does not execute external actions.
- POST /v1/chat accepts the latest user message and an optional conversation_id. Chat history is persisted per user.
- GET /v1/conversations lists saved chats; GET /v1/conversations/{id}/messages reads one; DELETE removes one.
- POST /v1/vault/secrets stores an encrypted provider key; GET lists metadata only; DELETE removes it.

## Security and deployment notes
Registration is currently open. Before public launch, add email verification, registration throttling, login rate limits, password reset, token revocation, stronger session controls, CSRF protections for browser sessions, and abuse monitoring. Store NOVA_AUTH_SECRET, NOVA_AI_API_KEY, database credentials, and NOVA_VAULT_ENCRYPTION_KEY only in the server's private environment. Back up PostgreSQL and use persistent storage if running SQLite.

The analysis pipeline is model-backed but has no external tools, autonomous browser, isolated command executor, payment/messaging integrations, or native Android/iOS application. Approval records are consent records only and do not authorize any actual operation by a worker. The initial text classifier is not a security boundary. Do not expose this service publicly with sensitive privileges until the remaining controls and a security review are complete.
