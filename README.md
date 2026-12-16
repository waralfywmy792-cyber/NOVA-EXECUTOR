# NOVA EXECUTOR

A secure, human-controlled multi-agent task platform. This is an active development build, not a production-ready autonomous agent.

## Implemented foundation
- FastAPI backend with health, task intake, plan-preview, and AI chat endpoints.
- Server-side OpenAI-compatible provider gateway. Provider credentials are read only from server environment variables and are never returned by the API.
- Responsive black-and-purple web command-center prototype.
- Specialist-agent catalogue and deterministic request router.
- Basic high-impact action approval classifier.
- NOVA VAULT encryption primitives (requires a server-side Fernet key).
- PostgreSQL schema for users, tasks, approvals, encrypted secrets, and audit events.
- GitHub Actions test workflow.

## Run locally
Python 3.11+:
1. Copy .env.example to .env.
2. Install: pip install -e ".[dev]"
3. Configure NOVA_AI_PROVIDER=openai, NOVA_AI_API_KEY, and optionally NOVA_AI_MODEL in the server-side .env.
4. Start: uvicorn nova_api.main:app --reload
5. Open http://127.0.0.1:8000 (dashboard) or /docs (API).

## AI chat API
Send POST /v1/chat with a JSON body containing messages, for example:
{"messages":[{"role":"user","content":"Hello"}]}
The configured provider must implement the OpenAI Chat Completions-compatible API. Set NOVA_AI_BASE_URL for a compatible provider endpoint. Never put API keys in the browser, mobile app, Git repository, or chat messages.

## Current limitations
The chat gateway is real but requires the operator to configure a provider key. Task intake is still in-memory. The planner is deterministic scaffolding; specialist roles are not autonomous workers. No database repository, production authentication, isolated execution sandbox, browser automation, mobile application, or cloud deployment is active. The risk classifier is not a complete security boundary. Do not expose this build publicly or use it for sensitive actions.

See docs/INTEGRATION_HANDOFF.md for the external setup contract. Never commit secrets or encryption keys.
