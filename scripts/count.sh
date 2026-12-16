#!/usr/bin/env bash
# Count VAX project files and lines (clean count: no .env, caches,
# database, or egg-info), and show the largest file.
set -euo pipefail

cd "$(dirname "$0")/.."

find . -type f \
  -not -path './.git/*' -not -path '*/__pycache__/*' \
  -not -path './.pytest_cache/*' -not -path './.ruff_cache/*' \
  -not -path './vax.egg-info/*' \
  -not -name '.env' -not -name '*.pyc' -not -name 'vax.db' \
  -print0 |
while IFS= read -r -d '' file; do
  printf '%s %s\n' "$(wc -l < "$file")" "$file"
done > /tmp/vax-count.$$.txt
trap 'rm -f /tmp/vax-count.$$.txt' EXIT

files=$(wc -l < /tmp/vax-count.$$.txt)
lines=$(awk '{s += $1} END {print s}' /tmp/vax-count.$$.txt)
largest=$(sort -rn /tmp/vax-count.$$.txt | head -1)

echo "VAX: $files files, $lines lines"
echo "largest file: $largest"
