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

## Dispatch and vault
- `POST /v1/dispatch`, `GET /v1/dispatch`, advance/fail step endpoints
- `GET/POST /v1/vault/secrets`, `POST .../{id}/rotate`, `POST .../{id}/revoke`,
  `DELETE .../{id}` — values are encrypted and never returned

## Chat and conversations
- `POST /v1/chat` — `{messages:[{role,content}], conversation_id?}` →
  `{reply, model, conversation_id, title, context}`. The last message
  must be from the user. With `conversation_id`, stored history is the
  source of truth (other client messages are ignored, so assistant
  turns cannot be forged); without it only the last user message is
  used, unless `use_client_history:true` opts into persisting the
  supplied history for the new conversation.
- Optional chat fields (defaults = historical behaviour): `title`
  (new conversations only; otherwise a title is derived locally from
  the first user turn, with markdown/URLs/secrets stripped),
  `context_messages` 1..60 (default 19 stored turns kept verbatim),
  `context_token_budget` 256..32000 (default 6000, heuristic estimate),
  `summarize_context` (default true: older turns are folded into a
  local extractive summary system message instead of being dropped;
  the newest message is always sent, truncated if huge),
  `include_memory` / `memory_limit` 0..20 (long-term memory injected
  into the system prompt, capped at 6000 chars). The response
  `context` reports stored/included/summarized/dropped counts,
  estimated tokens, truncation and memory use.
- Provider failures keep their historical status codes — 503 when no
  provider/key is configured (or the stored vault credential cannot be
  decrypted), 502 for provider errors — and add headers
  `X-NOVA-Error-Category` (`auth`, `rate_limit`, `quota`, `timeout`,
  `unavailable`, `model_not_found`, `request_too_large`,
  `bad_request`, `refusal`, `content_filter`, `empty_response`,
  `malformed_response`, `not_configured`, `credential`),
  `X-NOVA-Error-Retryable: true|false`, and `Retry-After` when the
  provider sent one. Provider response bodies are never echoed.
- `GET /v1/chat/provider` — provider/model/endpoint host and whether a
  server or per-user key is configured; never returns key material.
- `POST /v1/conversations` `{title?}` — create an empty conversation
  (title derived on its first chat when still the default).
- `GET /v1/conversations?q=&limit=&offset=&sort=updated|created|title`
  — bare list as before, enriched with `created_at`, `message_count`,
  `last_role`, `last_message_preview` (redacted), `last_message_at`.
  `q` searches titles and message text with Arabic normalization
  (ة/ه, ي/ى, diacritics, Arabic-Indic digits).
- `GET /v1/conversations/search?q=&limit=` — title/message hits with
  `matched_in`, role and a redacted snippet (max 3 message hits per
  conversation).
- `GET /v1/conversations/{id}` — summary plus `first_message_at`.
- `PATCH /v1/conversations/{id}` `{title}` — rename (1..120 chars).
- `POST /v1/conversations/{id}/title/suggest` `{apply?, max_length?}` —
  locally derived title from the first turns; `apply:true` saves it.
- `GET /v1/conversations/{id}/context?context_messages=&
  context_token_budget=&summarize_context=&include_memory=&
  memory_limit=&include_messages=` — preview the exact context window
  (summary, counts, token estimate, memory block) without an AI call.
- `GET /v1/conversations/{id}/messages?limit=&offset=&order=asc|desc&
  q=&role=user|assistant` — paginated/filterable; each message now
  also carries its `id`.
- `DELETE /v1/conversations/{id}` — delete with its messages.
  Create/rename/delete are written to the audit log.

## Long-term memory
- `POST /v1/memory` `{title, content, tags?, importance? 1..5, pinned?}`
  → stored entry with automatic category/language/suggested tags and
  `possible_duplicates`. `GET/PATCH/DELETE /v1/memory/{id}` as before;
  views also carry `age_days` and `is_stale` (≥90 days, unpinned,
  importance ≤3).
- `POST /v1/memory/bulk` `{items:[... up to 20], skip_duplicates?,
  duplicate_threshold?}` — per-item outcomes (`created` / `skipped` /
  `errors` with counts); partial success is reported, not fatal.
  201 when at least one entry was created, otherwise 200.
- `GET /v1/memory?q=&tag=&category=&pinned=&min_importance=&
  language=ar|en|mixed|unknown&updated_after=&updated_before=&
  sort=relevance|updated|created|importance|title&limit=&offset=` —
  `{memories, count, total, limit, offset, filters}`. `q`/`tag`/
  `category` use the ranked Arabic-normalized search (top-200 window);
  an inverted date range is a 422.
- `GET /v1/memory/search?q=&category=&tag=&pinned=&min_importance=&
  language=&min_score=&sort=&limit=&offset=` — ranked results with
  `score`, `matched_terms`, `matched_in` (title/content/tags) and a
  redacted `snippet`; `count` is the page size, `total` all matches.
- `GET /v1/memory/tags?limit=` — tag cloud (normalized grouping) with
  count, pinned count, max importance, last update, display form.
- `GET /v1/memory/categories` — per-category count, Arabic label,
  pinned count, average importance, language breakdown.
- `GET /v1/memory/context?q=&limit=&max_chars=` — preview the memory
  block a chat call would inject for `q`: text (line-capped),
  `estimated_tokens`, `truncated`, and the entries used. No AI call.
- `GET /v1/memory/summary`, `/graph`, `/duplicates`, `/stale`,
  `GET /v1/memory/{id}/related` — as before.
- `POST /v1/memory/{id}/pin` `{pinned}` — pin/unpin directly.
- `POST /v1/memory/{id}/review` — mark reviewed now, clearing the
  entry from the stale list without changing its content.
  All memory endpoints are scoped to the caller; another user's entry
  id is a 404 everywhere, including pin/review/related.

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

## Quick Reply (نظام الرد السريع)
- `POST /v1/quickreply/reply` `{text, name?}` — instant stored reply
  with intent/confidence/source/duration_ms, or `needs_ai: true`
- `POST /v1/quickreply/detect`, `GET /v1/quickreply/catalog`
- `GET/PUT /v1/quickreply/templates`,
  `DELETE /v1/quickreply/templates/{slug}` — owner templates
- `GET /v1/quickreply/stats`, `POST /v1/quickreply/cache/clear`
