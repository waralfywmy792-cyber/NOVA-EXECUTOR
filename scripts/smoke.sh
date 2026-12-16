#!/usr/bin/env bash
# Smoke-check a deployed NOVA EXECUTOR. Usage:
#   scripts/smoke.sh https://your-app.example.com
# Checks liveness, readiness (real DB probe) and the public API index.
# Prints no secrets; /ready reports configuration as booleans only.
set -euo pipefail

BASE="${1:-http://127.0.0.1:8000}"
BASE="${BASE%/}"
PYTHON="${PYTHON:-python3}"

check() {
  path="$1"
  echo "== GET $BASE$path =="
  "$PYTHON" - "$BASE$path" <<'PY'
import json, sys, urllib.request
url = sys.argv[1]
with urllib.request.urlopen(url, timeout=15) as response:
    body = response.read().decode("utf-8", "replace")
    print("HTTP", response.status)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        print(body[:500]); raise SystemExit(1)
    for key in ("status", "service", "version", "database",
                "database_tables", "degraded"):
        if key in data:
            print(f"{key}: {data[key]}")
    # /api-info has no status field; health endpoints must be ok/ready.
    if "status" in data and data["status"] not in ("ok", "ready"):
        raise SystemExit(f"unexpected status: {data['status']}")
PY
}

check /health
check /ready
check /api-info
echo "smoke: OK — افتح $BASE من الموبايل وسجل دخولك"
