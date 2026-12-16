# VAX

VAX is an in-development, human-controlled AI task platform. It is not yet a production autonomous agent and must not be used to perform sensitive external actions.

## Implemented
- FastAPI backend and responsive web workspace with account sign-in/registration, AI conversation, task history, approvals, agent directory, and VAX VAULT controls.
- Installable progressive web app shell for Android and desktop browsers.
- OpenAI-compatible server-side AI gateway for chat and task analysis.
- SQLite development persistence and PostgreSQL support through SQLAlchemy + psycopg.
- Account registration/login, scrypt password hashes, signed expiring bearer tokens, and per-user access isolation.
- Persistent per-user tasks, approvals, audit events, and chat conversation history.
- Database-backed worker queue with atomic task claiming, stale-job recovery, and a separate worker process.
- Three-stage model-backed VAX analysis pipeline (BRAIN, selected specialist, SHADOW) with persisted results.
- Per-user encrypted provider-key storage through VAX VAULT. Secret values are never returned by API responses.
- Docker images for web/API and worker, Railway configuration, and GitHub Actions tests.
- Login throttling, logout-all, session/device management, password reset and email verification (delivery needs a configured email provider).
- VAX VAULT rotation and revocation; revoked keys stop being used immediately.
- Tool Registry with per-tool permissions/risk; high-risk tools need human approval and run exactly once.
- Isolated sandbox for safe Python snippets, long-term per-user memory, and multi-agent dispatch with step tracking.
- Read-only browser agent: approved, allowlisted HTTPS pages only, returning title, description, headings, text, images, metadata and deduplicated internal/external links. See docs/API.md.
- Stronger worker queue: priorities, exponential retry backoff in the database, staged progress, cancellation, stale recovery.

## Local setup
Requires Python 3.11+.
1. Copy .env.example to .env.
2. Generate secrets:
   - Auth secret: python -c "import secrets; print(secrets.token_urlsafe(48))"
   - Fernet key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
3. Set VAX_AUTH_SECRET and VAX_VAULT_ENCRYPTION_KEY in the server environment.
4. For local development, use VAX_DATABASE_URL=sqlite:///./vax.db. For production, use a managed PostgreSQL URL and backups.
5. Install: pip install -e ".[dev]"
6. Set VAX_AI_PROVIDER=openai and configure either VAX_AI_API_KEY on the server or save a per-user provider key through /v1/vault/secrets.
7. Start the API: uvicorn vax_api.main:app --host 0.0.0.0 --port 8000
8. Start the worker in a second process: python -m vax_api.worker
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
- Browser agent: set VAX_INTEGRATION_ALLOWED_HOSTS, then POST /v1/browser/fetch creates an approval; approve and execute once.

## Deployment notes
Deploy the web/API service from the **main** branch with railway.json and Dockerfile. Create a second Railway service from the same repository and branch and select railway.worker.json (Dockerfile.worker). Both services must share the same VAX_DATABASE_URL, VAX_AUTH_SECRET, and VAX_VAULT_ENCRYPTION_KEY. Keep a persistent volume if using SQLite; PostgreSQL is recommended for multiple services. Deployment templates are committed, but no cloud service or domain is provisioned by a GitHub commit.

## Security and remaining work
Registration is invite-only in production when VAX_INVITE_ONLY=true. The first owner account must match VAX_OWNER_EMAIL; only that account can issue hashed, expiring invitations. Development defaults may be changed explicitly for local testing. Implemented account controls include login throttling, email-verification and password-reset flows (delivery requires a configured Resend provider), signed expiring tokens, revocable sessions, and per-user access checks. Remaining launch controls include registration throttling/CAPTCHA, breached-password checks, a complete CSRF/session-hardening design, automated security notices, master-key re-encryption tooling, database migration/version management, automated backups, monitoring, abuse detection, load testing, and independent security review. Store VAX_AUTH_SECRET, VAX_AI_API_KEY, database credentials, and VAX_VAULT_ENCRYPTION_KEY only in the server's private environment. Never put real secrets in GitHub or this chat.

The worker pipeline is model-backed and performs analysis only. The repository includes a restricted tool registry, a no-import/no-file/no-network Python interpreter, and an approval-gated read-only browser fetcher; it does not provide general OS command execution, interactive browser automation, booking/payment/messaging transactions, or native Android/iOS binaries. The ten specialist roles are catalogued, but they are not ten independent always-on autonomous workers; the active model pipeline uses BRAIN, a selected specialist, and SHADOW. Approval records for task analysis are consent records and do not authorize arbitrary external actions. The initial text classifier is not a security boundary. Do not expose this service publicly with sensitive privileges until the remaining controls and an independent security review are complete.

## Browser agent and outbound integrations (operations)

Outbound fetching is off until the owner allowlists hosts. Nothing is
fetched without a human approval, and an approved fetch runs exactly once.

```bash
# Exact hosts and/or subdomain wildcards, comma separated. A wildcard
# covers subdomains at any depth, never the apex itself.
VAX_INTEGRATION_ALLOWED_HOSTS=example.com,*.docs.example.org
VAX_INTEGRATION_TIMEOUT_SECONDS=10
VAX_INTEGRATION_MAX_RESPONSE_BYTES=262144
```

Rules enforced on every outbound request (`vax_api/services/integrations.py`):

- HTTPS only, port 443 only, no embedded credentials, no redirects followed.
- The host must be allowlisted and resolve **only** to public addresses.
  Private, loopback, link-local (including the cloud metadata address),
  CGNAT `100.64.0.0/10`, documentation/benchmark ranges, IPv4-mapped IPv6,
  6to4, Teredo and NAT64 forms are all refused, as are `localhost`,
  `.local`/`.internal` names and malformed host labels. One non-public DNS
  answer refuses the whole request (DNS-rebinding defence).
- Response size and time are hard-capped; a declared `Content-Length`
  above the cap is refused before the body is read.
- Only safe response headers are surfaced (`content-type`, `etag`, …);
  `Set-Cookie` and friends never reach API responses or logs.

Endpoints:

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /v1/browser/policy` | yes | Limits and allowlist **count** (host names stay private) |
| `POST /v1/browser/validate` | yes | Pre-flight a URL: shape + allowlist + SSRF, no fetch, no approval |
| `POST /v1/browser/fetch` | yes | Creates a pending approval, returns 403 with its id |
| `POST /v1/approvals/{id}/execute` | yes | After approval, fetches exactly once |

Extraction is a pure HTML parse: scripts never run, forms are counted but
never submitted, `<base href>` is honoured, duplicate links keep the first
anchor text, and non-HTML responses return bounded plain text with the
same result shape (`is_html: false`).

## Health, metrics, tools and sandbox endpoints

| Endpoint | Auth | Notes |
|---|---|---|
| `GET /health`, `GET /health/live` | no | Liveness only; never touches the database |
| `GET /ready`, `GET /health/ready` | no | Real `SELECT 1` + latency; **503** when the database is down |
| `GET /v1/metrics` | yes | Runtime, workspace totals, error rate, tool/sandbox/integration summaries |
| `GET /v1/tools?q=&category=&risk=&requires_approval=` | yes | Filtered registry plus summary counts |
| `GET /v1/tools/summary`, `GET /v1/tools/{name}` | yes | Counts only / one tool's public contract |
| `POST /v1/tools/{name}/run` | yes | Safe tools run now; high-risk tools create an approval |
| `GET /v1/sandbox/limits` | yes | The enforced sandbox bounds, for honest UI copy |
| `POST /v1/sandbox/check` | yes | Syntax-only pre-flight; names blocked imports, executes nothing |
| `POST /v1/sandbox/run` | yes | Restricted interpreter: no imports, files or network |

`/ready` also reports configuration as booleans/counts only (auth secret
set, AI provider chosen, vault key set, allowlist size, email provider
chosen). Missing optional configuration appears under `degraded` without
failing readiness. Secret values and allowlisted host names are never
included in health, metrics, policy or audit output; tool audits record
argument **keys**, never values.

Point orchestrator liveness probes at `/health` and readiness/load-balancer
checks at `/ready`. Do not use `/ready` for liveness: a database outage
would restart healthy processes instead of just pausing traffic.

## Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| Browser panel says reading is switched off | Empty allowlist | Set `VAX_INTEGRATION_ALLOWED_HOSTS`, restart, `GET /v1/browser/policy` |
| `host is not allowlisted` | Host (or its apex) not listed | Wildcards never cover the apex; list it explicitly |
| `host resolves to a non-public address` | DNS returns private/CGNAT/metadata address | Fix the host's DNS; this refusal is intentional |
| `redirects are not followed` | Page answers 3xx | Allowlist and request the final HTTPS URL directly |
| `response exceeds size limit` | Page larger than the cap | Raise `VAX_INTEGRATION_MAX_RESPONSE_BYTES` deliberately |
| `/ready` returns 503 | Database unreachable | `database_latency_ms`, `VAX_DATABASE_URL`, provider status |
| `/ready` lists `degraded` items | Optional config missing | Set the named provider/key; API still serves other features |
| Tool run returns 403 | High-risk tool | Approve it in Approvals, then execute exactly once |
| Sandbox refuses code | Import/file/network attempt or limits | `POST /v1/sandbox/check` explains before running |

## Verification

```bash
python -m pytest tests/test_browser_worker.py tests/test_security_perf.py   tests/test_approvals_integrations.py -q
node --check web/service-worker.js
curl -s localhost:8000/health
curl -s localhost:8000/ready
```

The browser/integration tests use mocked transports and resolvers; no test
makes a real external connection.


## Closed beta, usage budget and legal pages

Production registration is closed by default in the deployment templates. Set `VAX_OWNER_EMAIL` to the operator's account email and keep `VAX_INVITE_ONLY=true`. The first account may bootstrap only when its email exactly matches the configured owner email and the database has no users. The owner can create an invitation with `POST /v1/auth/invites`; invite codes are shown once and only their hashes are stored. Invite creation requires the configured owner account. Do not share owner credentials.

AI chat has a configurable rolling 24-hour per-account request allowance (`VAX_AI_DAILY_REQUEST_LIMIT`, default 40) and a per-message character ceiling (`VAX_AI_MAX_INPUT_CHARS`, default 20,000). `GET /v1/usage` shows the account's current allowance. This is a request budget, not exact provider-token billing; set a provider-side hard spending cap as well.

Public information pages: `/about` and `/legal`. The legal page is intentionally marked as a draft with placeholders. It is not a final GDPR compliance certificate: complete the controller identity, processors, retention schedule, international transfers, cookie inventory and contact details, then obtain EU/Italian legal review before public launch.

## Operations templates

- PostgreSQL and Redis run privately on the Compose network; Redis is provisioned for future shared caching/coordination and is not yet a required application dependency.
- Optional Caddy profile provides automatic HTTPS: set `VAX_DOMAIN`, point DNS to the host, then run `docker compose --profile https up -d`.
- Run `deploy/backup-postgres.sh` from a host scheduler (daily recommended); store encrypted off-host copies and test restores. The script retains a bounded local history but cannot configure a cloud backup account.
- API and worker containers run as non-root. Worker additionally uses a read-only root filesystem, dropped Linux capabilities and no-new-privileges.
- Health probes are `/health` and `/ready`; production operators still need external uptime/error alerting and restore drills.
