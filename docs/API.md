# NOVA EXECUTOR API

Base path: `/v1`. Interactive docs: `/docs`. Health: `GET /health`,
readiness: `GET /ready`. All `/v1` endpoints except register/login and
password-reset request need `Authorization: Bearer <token>`.

## Accounts and sessions
- `POST /v1/auth/register` — email + password (12+ chars) → bearer token
- `POST /v1/auth/login` — throttled per email+IP, HTTP 429 when locked
- `POST /v1/auth/logout` — revoke the current token
- `POST /v1/auth/logout-all` — invalidate every token on every device
- `GET /v1/auth/sessions` — active sessions/devices
- `DELETE /v1/auth/sessions/{jti}` — revoke one session
- `POST /v1/auth/password-reset/request` / `/confirm` — hashed, expiring,
  single-use tokens; delivery needs a configured email provider
- `POST /v1/auth/email-verify/request` / `/confirm`

## Tasks and worker
- `POST /v1/tasks` — `{instruction, priority?}` priority -10..10
- `GET /v1/tasks`, `GET /v1/tasks/{id}` — status, progress, stage, attempt,
  priority, `available_at` (retry backoff time)
- `POST /v1/tasks/{id}/run` — schedule a queued task for the worker
- `POST /v1/tasks/{id}/cancel` — cancel queued/scheduled/running task
- Worker order: highest priority first, then oldest; retries use
  exponential backoff stored in `available_at`; stale running tasks are
  re-queued or failed after `NOVA_WORKER_MAX_ATTEMPTS`.

## Approvals and audit
- `GET /v1/approvals` — pending/decided approvals (they expire)
- `POST /v1/approvals/{id}` — `{decision: approved|rejected, reason}`
- `POST /v1/approvals/{id}/execute` — run an approved high-risk tool once
- `GET /v1/audit` — the caller's audit events

## Tools, sandbox, browser
- `GET /v1/tools` — registry with permission, risk, approval requirement
- `POST /v1/tools/{name}/run` — `{args}`; high-risk tools return 403 with
  an `approval_id` instead of running
- `POST /v1/sandbox/run` — safe Python snippets only (no imports/files/net)
- `POST /v1/browser/fetch` — `{url}`; never fetches directly. Validates the
  URL (HTTPS, allowlisted host, SSRF checks), creates an approval, and
  returns 403 with `approval_id`. After approval, execute once via
  `POST /v1/approvals/{id}/execute` to get title, text and links.
  Configure hosts with `NOVA_INTEGRATION_ALLOWED_HOSTS=example.com,*.example.org`.

## Memory, dispatch, vault, chat
- `GET/POST /v1/memory`, `GET/PUT/DELETE /v1/memory/{id}` — long-term memory
- `POST /v1/dispatch`, `GET /v1/dispatch`, advance/fail step endpoints
- `GET/POST /v1/vault/secrets`, `POST .../{id}/rotate`, `POST .../{id}/revoke`,
  `DELETE .../{id}` — values are encrypted and never returned
- `POST /v1/chat`, `GET /v1/conversations`, messages endpoints

## Run locally
```bash
pip install -e ".[dev]"
export NOVA_AUTH_SECRET=...        # long random secret
export NOVA_VAULT_ENCRYPTION_KEY=... # Fernet key
uvicorn nova_api.main:app --port 8000
python -m nova_api.worker          # second process
```

## Notifications, preferences, metrics, data
- `GET /v1/notifications?unread_only=&limit=`, `POST /v1/notifications/{id}/read`,
  `POST /v1/notifications/read-all`, `DELETE /v1/notifications/{id}`
- `GET/PUT /v1/preferences` — validated language/theme/timezone/agent settings
- `GET /v1/metrics` — runtime counters plus the caller's workspace totals
- `GET /v1/data/export` — the caller's data as JSON (never passwords or
  vault values); `POST /v1/data/import` restores memories and preferences,
  skipping duplicates
