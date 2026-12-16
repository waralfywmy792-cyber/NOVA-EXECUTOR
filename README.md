# NOVA EXECUTOR

Secure multi-agent task execution platform. This is the initial backend foundation, not the finished system.

## Run
Python 3.11+:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
uvicorn nova_api.main:app --reload
```

Open `/docs`; health check: `/health`.

Copy `.env.example` to `.env`. Never commit real secrets. Tests: `pytest`.

Current phase: FastAPI health/task APIs, in-memory task intake, agent registry, conservative request policy, PostgreSQL schema baseline, tests. Persistent storage, authentication, provider integration, workers, mobile app and deployment are future phases.