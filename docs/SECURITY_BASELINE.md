# Security baseline and known limitations

## Implemented

### Accounts and passwords
- Provider keys and authentication secrets are server-side only; no secrets are committed.
- Passwords are stored as salted scrypt hashes (16-byte random salt); a helper flags any stored hash that is not in the current format so it can be upgraded on next sign-in.
- One password policy (`nova_api/services/auth.py`) is enforced at registration and password reset: at least 12 characters, at least three character classes, a minimum strength score, and rejection of common passwords, the account's email name, the app name, keyboard walks, and long sequences. `GET /v1/auth/password-policy` publishes the rules and `POST /v1/auth/password-policy/check` scores a candidate locally; the candidate is never stored, logged, or echoed back. Issues carry English and Arabic messages.
- A weak new password is rejected before the single-use reset token is consumed, so the reset link is not burned by a bad choice.
- Login is throttled per account+IP and per IP using database-backed attempt records shared by every worker; failures return a generic message that does not reveal whether the account exists.
- Password reset and email verification use random single-use expiring tokens stored only as SHA-256 hashes. A fresh request invalidates earlier unused tokens for the same purpose. Delivery requires a real mail provider (Resend); without one the API honestly reports `not_configured` instead of pretending a message was sent.
- Account emails are bilingual (English + Arabic), plain-text and HTML, state the link expiry, and warn that NOVA never asks for passwords or vault keys by email. Token-free security notices exist for password changed, new-device login, and vault rotation reminders. Email addresses are masked (`sa***@example.com`) in summaries.

### Sessions and devices
- Signed, expiring bearer tokens protect task, approval, vault, chat, and conversation endpoints. Tokens issued implausibly far in the future, or expiring before issue, are rejected.
- Every sign-in creates a revocable device session. Logout revokes the current token; logout-all and password reset invalidate every session; one device can be revoked without touching the others.
- `GET /v1/auth/sessions` lists only the owner's sessions, each with an explainable risk score (idleness, session age, different network, new device, unverified email) and Arabic/English reasons. Raw IPs and user-agents are never returned; only coarse device labels and hashed network comparisons are used.
- `GET /v1/auth/security-summary` returns the owner's masked email, verification state, account age, active/high-risk session counts, the password policy, and actionable recommendations.
- Task, approval, vault, chat, conversation, and session queries are scoped to the authenticated user; another user's objects return 404.

### Vault
- Vault values are encrypted with Fernet using a server-side `NOVA_VAULT_ENCRYPTION_KEY`; APIs return metadata only, never values.
- Every secret reports age, days since rotation, the rotation deadline (90-day policy, warning from 14 days before), and a fresh/due-soon/overdue/revoked status with bilingual recommendations.
- `GET /v1/vault/health` summarises the owner's keys into counts and rotation alerts (most urgent first) without any value-like field. `GET /v1/vault/secrets?status_filter=overdue|due_soon|fresh|revoked|active` filters the list, and `GET /v1/vault/secrets/{id}` returns one owned secret's metadata.
- Saving or rotating returns shape warnings (placeholder/test-looking keys, unexpected prefix, embedded whitespace, low variety) without echoing the value, so test keys are not mistaken for real ones.
- Save, rotate, revoke, and delete are written to the audit log without the value itself.

### Platform
- API responses receive basic security headers; versioned API responses use `Cache-Control: no-store`.
- High-impact requests are paused for human approval. Approval records do not run actions.
- Chat history is stored in the configured database and can be deleted by the account owner. It is not encrypted by NOVA VAULT; use managed database encryption at rest and strict database access controls.

## Not yet production-ready
- There is no full CSRF/session-hardening design for browser cookie authentication (the current web UI keeps a token in sessionStorage).
- Registration is not rate-limited beyond the password policy, and there is no CAPTCHA or breached-password corpus check; the common-password blocklist is a small built-in set, not a full dictionary.
- Session risk is a heuristic signal for the owner, not an authorization boundary; it does not block sign-ins by itself.
- Vault master-key rotation and secret re-encryption are not implemented; rotating a stored provider key is supported, rotating the Fernet master key still needs operator tooling.
- Security-notice emails are renderable and deliverable, but automatic sending on password change or new-device login is not wired into those flows yet.
- The high-impact classifier is heuristic and is not an authorization boundary.
- Database migrations/backups, production monitoring, abuse detection, load testing, and independent security testing remain required.

Never commit .env files, provider keys, database URLs, auth secrets, or Fernet keys. Do not expose this development service publicly or connect it to privileged accounts until the remaining controls have been implemented and independently reviewed.
