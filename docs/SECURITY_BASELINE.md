# Security baseline

- Never commit `.env`, API keys, database URLs, or access tokens.
- Provider keys must remain server-side and must never be sent to mobile clients.
- Use least-privilege database credentials and TLS in deployment.
- Task intake is not a shell; arbitrary command execution is disabled.
- Production requires authentication, authorization, audit logs, rate limits, secret encryption, and approval gates.
- Destructive operations must be scoped and require explicit user confirmation.
