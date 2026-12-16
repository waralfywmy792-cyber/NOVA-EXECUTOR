# نظام التشفير · Encryption System

Per-user encryption inside NOVA EXECUTOR, linked to the Vault and
Stealth systems. Training-lab data only in every example and test.

## How it works

- Each user owns versioned data-encryption keys (DEKs), generated
  server-side and wrapped with the NOVA VAULT master key
  (`NOVA_VAULT_ENCRYPTION_KEY`) before storage. The database never
  holds a raw key and the API never returns one.
- Encryption is AES-256-GCM (installed `cryptography` library) and
  produces a self-describing envelope: algorithm, key id/version,
  nonce, ciphertext, and SHA-256/HMAC verification fingerprints.
- Any tampering with the ciphertext fails GCM authentication and
  decryption is refused.
- Rotation mints a new active version; the old version retires to
  decrypt-only. Revoked keys neither encrypt nor decrypt.
- Before encrypting text, the Stealth system scans it and reports
  categories/counts only; `redact_first` encrypts the redacted text.
- Audit events carry labels, versions, sizes and fingerprints only —
  never plaintext, ciphertext bodies, or key material.
- Limits: text 256 KB, file content 512 KB (base64 in JSON).

## Endpoints (authenticated, `/v1`)

| Endpoint | Purpose |
|---|---|
| `GET /crypto/status` | Algorithm, vault master-key state, key counts |
| `GET /crypto/keys` | Key metadata only |
| `POST /crypto/keys` | Create a labeled key |
| `POST /crypto/keys/{id}/rotate` | New active version, old retires |
| `POST /crypto/keys/{id}/revoke` | Refuse all further use |
| `POST /crypto/encrypt` | Encrypt text (`redact_first` optional) |
| `POST /crypto/decrypt` | Decrypt a text envelope |
| `POST /crypto/encrypt-file` | Encrypt base64 file content |
| `POST /crypto/decrypt-file` | Decrypt a file envelope |
| `POST /crypto/verify` | Fingerprint/auth check, no plaintext returned |

Without `NOVA_VAULT_ENCRYPTION_KEY`, key creation answers 503
honestly instead of storing anything unwrapped.

## Rust core

`systems/crypto-rust/` mirrors the fingerprint layer in pure Rust
(SHA-256 + constant-time comparison) with unit tests. It is **not
built in the current environment** (no `cargo`/`rustc`); the Python
core is the tested running implementation and does not depend on it.
