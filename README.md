# NOVA EXECUTOR
A secure, human-controlled multi-agent task platform. The current repository is an early development build, not a production-ready autonomous agent.

## Current foundation
- FastAPI backend with health, task-intake, and plan-preview endpoints.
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
3. Start: uvicorn nova_api.main:app --reload
4. Open http://127.0.0.1:8000 (dashboard) or /docs (API).

## Important limitations
Task intake is currently in-memory. No real AI provider, login/authentication, database repository, autonomous agent workers, browser automation, mobile application, or cloud deployment is active. The planner is deterministic scaffolding, and its risk classifier is not a complete security boundary. Do not expose this build publicly or use it for sensitive actions.

See docs/INTEGRATION_HANDOFF.md for the external setup contract. Never commit secrets or encryption keys.
