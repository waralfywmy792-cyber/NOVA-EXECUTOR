#!/usr/bin/env bash
# VAX doctor: quick diagnosis of what is configured and what is still
# missing for a full run.  Prints booleans only, never secret values.
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"

echo "== VAX doctor =="

if "$PYTHON" -c "import vax_api" 2>/dev/null; then
  echo "ok    vax_api importable"
else
  echo "MISS  vax_api not importable — run: $PYTHON -m pip install -e ."
fi

for name in VAX_AUTH_SECRET VAX_VAULT_ENCRYPTION_KEY VAX_AI_PROVIDER \
            VAX_AI_API_KEY VAX_DATABASE_URL VAX_ENVIRONMENT; do
  if [ -n "${!name:-}" ]; then
    echo "ok    $name is set"
  else
    echo "MISS  $name is not set (set it in the server environment)"
  fi
done

if [ -f .env ]; then
  echo "ok    local .env present (values never printed)"
else
  echo "note  no local .env — copy .env.example and fill it locally"
fi

echo "doctor: done — الناقص فوق هو اللي محتاج يتظبط في الاستضافة"
