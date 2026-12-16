# VAX integration and operations handoff

This repository contains the VAX application, API, worker, web/PWA client, database models, tests, and deployment templates. A GitHub merge does **not** create a hosting account, provision a cloud database, configure an AI-provider credential, or publish a public URL.

## Canonical source

- Repository: `waralfywmy792-cyber/NOVA-EXECUTOR`
- Production candidate branch: `main`
- API entry point: `vax_api.main:app`
- Worker entry point: `python -m vax_api.worker`
- API image: `Dockerfile`
- Worker image: `Dockerfile.worker`

Do not deploy the historical `nova-foundation` branch. It was integrated into `main`.

## What is in the repository

- FastAPI application and responsive web workspace/PWA.
- Per-user accounts, login throttling, signed expiring tokens, revocable sessions, account recovery and email-verification endpoints.
- OpenAI-compatible server-side AI gateway; provider credentials can be supplied by the server or encrypted per-user through VAX VAULT.
- Persistent tasks, approvals, audit events, chat history, memory, preferences, notifications and dispatch records.
- Background worker with atomic database claims, persisted progress, cancellation and retry/backoff behavior.
- Ten specialist role definitions. The current model-backed task pipeline actively runs BRAIN, a selected specialist and SHADOW; the remaining catalogue entries are not separate always-on workers.
- Restricted tool registry, a bounded Python interpreter with no imports/files/network, and approval-gated read-only browser fetching.
- Docker, Docker Compose, Railway and Render deployment templates.
- Automated tests for API behavior, persistence, auth, worker, browser, sandbox, tools, deployment manifests and web JavaScript.

## Required server configuration

Use a managed PostgreSQL database for a multi-service deployment. Configure these values in the hosting provider's private environment, never in source control:

- `VAX_ENVIRONMENT=production`
- `VAX_DATABASE_URL`: PostgreSQL connection string.
- `VAX_AUTH_SECRET`: cryptographically random secret, at least 32 characters.
- `VAX_VAULT_ENCRYPTION_KEY`: valid Fernet key; keep identical on API and worker services and back it up securely.
- `VAX_AI_PROVIDER=openai` (or `openai_compatible`) and `VAX_AI_API_KEY`: a real provider credential, if AI chat/analysis is required.
- `VAX_AI_BASE_URL` and `VAX_AI_MODEL`: match the provider.
- `VAX_APP_BASE_URL`: final HTTPS application URL.
- Email provider settings if account recovery and verification email delivery are required.
- `VAX_INTEGRATION_ALLOWED_HOSTS` only if read-only external page fetching is deliberately enabled. Keep empty by default.

Generate secrets locally or in a trusted password manager. Never paste them into GitHub files, issue comments, or ChatGPT.

## Database behavior and migration warning

On startup, SQLAlchemy `Base.metadata.create_all` creates missing tables. The current `initialize_database()` also performs a limited set of additive column upgrades for selected existing tables. It is **not** a complete, versioned migration system and does not automatically execute every numbered SQL file in `database/`.

The SQL directory contains historical and feature-specific scripts, including legacy NOVA/VORX files and duplicate numeric prefixes. Do not blindly run every SQL file alphabetically against a live database. For a brand-new database, let the application initialize its tables. For an existing database, take a verified backup and review the exact schema delta before applying any manual SQL. Production-grade versioned migrations and tested rollback/restore procedures remain a launch requirement.

## Deploying API and worker

### Railway

1. Connect the GitHub repository and deploy branch `main`.
2. Create the API service using `railway.json` / `Dockerfile`.
3. Create a separate worker service from the same `main` branch using `railway.worker.json` / `Dockerfile.worker`.
4. Provision PostgreSQL and point both services to the same `VAX_DATABASE_URL`.
5. Set the same `VAX_AUTH_SECRET` and `VAX_VAULT_ENCRYPTION_KEY` on both services. Set AI/email values only where needed.
6. Generate an HTTPS domain for the API and set `VAX_APP_BASE_URL` to it.
7. Run `scripts/smoke.sh https://your-domain` and inspect `/ready`.

### Render

Create a Blueprint from `render.yaml` on `main`. Review the service and database plan/pricing before confirming. Enter all prompted secrets in Render. Ensure API and worker use the same database and encryption/auth secrets.

### Docker Compose

Copy `.env.example` to a private `.env`, generate all required values, set a strong `POSTGRES_PASSWORD`, then run:

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

Do not expose port 8000 directly to the public internet without HTTPS termination and an appropriate reverse proxy.

## Health checks and verification

- `GET /health`: process liveness.
- `GET /ready`: database readiness and secret-free configuration status; returns 503 when the database is unavailable.
- `GET /api-info`: public feature summary without credentials.
- `scripts/smoke.sh https://your-domain`: post-deployment smoke checks.
- CI on the merged foundation commit passed dependency installation, Python compilation, pytest, web JavaScript validation, deployment-manifest validation, API image build and worker image build.

A passing CI run verifies the tested repository snapshot. It does not prove that a cloud deployment, AI-provider call, email delivery, DNS, TLS, backups, or real external workflow is configured.

## Safety boundaries

- Chat and task-analysis worker do not perform arbitrary external transactions.
- The browser agent reads allowlisted HTTPS pages only, requires approval, refuses redirects and private/non-public DNS targets, and does not submit forms.
- The Python sandbox is a restricted interpreter, not an OS/container/VM isolation boundary.
- High-impact actions remain approval-gated; do not treat an approval record as proof that an external action was carried out.
- Keep payment, messaging, booking, account-management and shell privileges disconnected until a dedicated implementation, least-privilege policy, audit trail and independent security test exist.

## Remaining production launch gates

1. Versioned database migrations with backup/restore and rollback tests.
2. Registration abuse controls, complete browser CSRF/session protections, and automated security-notice delivery.
3. Operator-safe VAX VAULT master-key rotation/re-encryption.
4. Production monitoring, alerting, rate/usage limits, backups, load tests and penetration testing.
5. Cloud deployment using the owner's hosting account, private secrets, provider credentials, HTTPS domain and post-deployment smoke tests.
6. Native Android/iOS applications if store-distributed native apps are required. The current mobile-ready experience is a Progressive Web App; Flutter source is a separate client scaffold and has not been built/released here.

Do not describe VAX as production-ready until these gates have been completed and verified.
