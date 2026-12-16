# Security baseline and known limitations

## Implemented
- Provider keys and authentication secrets are server-side only; no secrets are committed.
- Passwords are stored as salted scrypt hashes.
- Signed, expiring bearer tokens protect task, approval, vault, chat, and conversation endpoints.
- Task, approval, vault, and conversation queries are scoped to the authenticated user.
- Vault values are encrypted with Fernet using a server-side NOVA_VAULT_ENCRYPTION_KEY; APIs return metadata only.
- API responses receive basic security headers; versioned API responses use Cache-Control: no-store.
- High-impact requests are paused for human approval. Approval records do not run actions.
- The model pipeline is analysis-only and has no tool execution capability.
- Chat history is stored in the configured database and can be deleted by the account owner. It is not encrypted by NOVA VAULT; use managed database encryption at rest and strict database access controls.

## Not yet production-ready
- Registration and login are not rate-limited; email verification and password reset are absent.
- Bearer tokens cannot currently be revoked before expiry.
- There is no full CSRF/session-hardening design for browser cookie authentication (the current web UI keeps a token in sessionStorage).
- The high-impact classifier is heuristic and is not an authorization boundary.
- Vault master-key rotation and secret re-encryption are not implemented.
- There is no background worker isolation, command sandbox, browser allowlist, or external-action tool registry.
- Database migrations/backups, production monitoring, abuse detection, load testing, and independent security testing remain required.

Never commit .env files, provider keys, database URLs, auth secrets, or Fernet keys. Do not expose this development service publicly or connect it to privileged accounts until the remaining controls have been implemented and independently reviewed.
