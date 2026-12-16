#!/usr/bin/env bash
# Run VAX locally for development.
# Safe defaults only: no secrets are created or printed here.  If
# VAX_AUTH_SECRET is unset the server generates an ephemeral one and
# existing sessions will not survive a restart (development only).
set -euo pipefail

cd "$(dirname "$0")/.."

HOST="${VAX_API_HOST:-127.0.0.1}"
PORT="${VAX_API_PORT:-8000}"
PYTHON="${PYTHON:-python3}"

if ! "$PYTHON" -c "import vax_api" 2>/dev/null; then
  echo "vax_api is not importable. Install first: $PYTHON -m pip install -e ." >&2
  exit 1
fi

echo "VAX (local) on http://$HOST:$PORT  — Ctrl+C to stop"
exec "$PYTHON" -m uvicorn vax_api.main:app --host "$HOST" --port "$PORT"
