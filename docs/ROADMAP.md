# VAX roadmap and current implementation status

## Implemented and committed on vax-foundation
1. FastAPI backend, Docker image, health/readiness endpoints, and GitHub Actions tests.
2. SQLAlchemy persistence with SQLite development support and PostgreSQL/psycopg support.
3. Account registration/login, salted scrypt password hashes, signed expiring bearer tokens, and per-user access isolation.
4. Persistent per-user tasks, approvals, audit events, and chat conversation history.
5. OpenAI-compatible provider gateway with server-side credentials and encrypted per-user provider keys in VAX VAULT.
6. Model-backed BRAIN -> selected specialist -> SHADOW task-analysis pipeline with persisted results.
7. Database-backed worker queue with atomic claims, stale-job recovery, and separate API/worker container configurations.
8. High-impact approval workflow; approvals record consent but never execute an external action.
9. Web workspace with login, AI conversation, chat history, task history, approval controls, agent directory, and vault management.
10. Installable PWA shell for Android/desktop browsers.
11. Tests covering API auth, persistence, task isolation, approvals, encrypted vault storage, conversation memory, provider gateway, agent pipeline, worker queue, and PWA routes.
12. Tool Registry with per-tool permission/risk, filterable listing (`q`, `category`, `risk`, `requires_approval`), summary/detail endpoints, and audit records that store argument keys only.
13. Restricted sandbox (no imports/files/network) with published limits and a syntax-only pre-flight endpoint that names blocked imports without executing code.
14. Read-only browser agent over an SSRF-hardened integration layer: HTTPS + allowlist + public-address-only DNS (CGNAT, mapped/6to4/Teredo/NAT64 and metadata ranges refused), no redirects, size/time caps, approval-before-fetch and execute-exactly-once. Extraction returns headings, metadata, images and deduplicated internal/external links.
15. Liveness (`/health`) separated from readiness (`/ready`, real database check, latency, 503 when down, secret-free configuration/degraded reporting); authenticated metrics with error rate and tool/sandbox/integration summaries.

## Still required before the intended full product
1. Worker retries, cancellation, progress reporting, dead-letter handling, and multi-worker load testing.
2. User-scoped tool allowlists and independent policy enforcement beyond the registry's permission/risk declarations.
3. OS-level isolated execution for arbitrary commands (the current sandbox is a restricted interpreter for snippets, not a container/VM boundary).
4. Authorized browser *automation* (clicking, forms, sessions) and external integrations for booking, messaging, documents, and other workflows. Read-only page extraction is implemented; automation is not.
5. Long-term semantic memory and user-controlled retention beyond the current saved conversation history.
6. Production authentication: registration throttling/CAPTCHA, breached-password checks, complete browser CSRF/session hardening, and automated security notices. Login throttling, verification/reset flows, token revocation and session management are already present.
7. Operator-safe VAX VAULT master-key rotation/re-encryption and provider usage limits. Per-secret rotation/revocation is present.
8. Native Android/iOS clients (the current PWA is installable but not a native app; Flutter client source is a scaffold, not a released build).
9. Versioned DB migrations, automated backups/restore tests, production observability, load tests, independent security review, penetration tests, and verified cloud deployment.

Do not mark any remaining item complete based only on a file or interface stub. External services (Railway, Supabase, and the model provider) must be configured and verified separately. No production service has been deployed by this repository update.

## Update: structure limits and growth batch
- The repository currently contains 255 tracked files on the integrated
  main snapshot. The local quality script checks an 800-line per-file
  ceiling; there is no enforced 100-file repository cap. Oversized modules
  were redistributed into existing files: shared tool/sandbox policy in
  `vax_api/services/policy.py`, tool handlers with their surfaces
  (text, data, quantitative, locale, validators), sandbox statement /
  call / builtin mixins, the CSS tail inline in `web/index.html`, and
  the second half of the enhanced workspace in `web/service-worker.js`
  behind a page-only guard.
- Accounts gained a checkable password policy, session risk scoring,
  a security summary, and vault rotation health reporting.
- Tasks, approvals, audit and dispatch gained filtering, statistics
  and explicit retry/approval guards; the worker gained a classified
  retry policy with anti-starvation priority aging.
- Notifications, preferences and data portability gained filtering,
  statistics, schema/reset, dry-run import validation and secret-key
  detection in exports.
- Still not done, honestly: native Android/iOS apps, OS-level sandbox
  isolation, browser automation beyond read-only fetching, semantic
  memory embeddings, master-key rotation, and a verified production
  deployment. Line count grows only with tested features.
