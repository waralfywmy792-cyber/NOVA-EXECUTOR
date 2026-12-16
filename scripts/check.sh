#!/usr/bin/env bash
# Local quality gate: file/line limits, syntax, and the full test suite
# on an isolated temporary database.  Training-lab data only.
set -euo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"

echo "== limits: no file over 800 lines =="
fail=0
while IFS= read -r -d '' file; do
  lines=$(wc -l < "$file")
  if [ "$lines" -gt 800 ]; then
    echo "OVER LIMIT: $file ($lines lines)" >&2
    fail=1
  fi
done < <(find . -type f \
  -not -path './.git/*' -not -path '*/__pycache__/*' \
  -not -path './.pytest_cache/*' -not -path './.ruff_cache/*' \
  -not -path './nova_executor.egg-info/*' \
  -not -name '*.pyc' -not -name 'nova.db' -print0)
[ "$fail" -eq 0 ] && echo "all files within 800 lines"

echo "== counts =="
files=$(find . -type f \
  -not -path './.git/*' -not -path '*/__pycache__/*' \
  -not -path './.pytest_cache/*' -not -path './.ruff_cache/*' \
  -not -path './nova_executor.egg-info/*' \
  -not -name '*.pyc' -not -name 'nova.db' | wc -l)
echo "files: $files"

echo "== python syntax =="
"$PYTHON" -m compileall -q nova_api tests

echo "== tests (isolated database) =="
TMPDB="$(mktemp -u /tmp/nova-check-XXXXXX.db)"
trap 'rm -f "$TMPDB"' EXIT
NOVA_DATABASE_URL="sqlite:///$TMPDB" "$PYTHON" -m pytest -q

echo "check.sh: OK"
