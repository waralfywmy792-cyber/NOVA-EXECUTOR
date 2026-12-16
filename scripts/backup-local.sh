#!/usr/bin/env bash
# Local backup of the development SQLite database and docs.
# Copies only; never deletes or overwrites an existing backup, and never
# prints file contents (the database may contain user data).
set -euo pipefail

cd "$(dirname "$0")/.."
DEST="${1:-backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
TARGET="$DEST/nova-backup-$STAMP"

if [ -e "$TARGET" ]; then
  echo "refusing to overwrite existing backup: $TARGET" >&2
  exit 1
fi
mkdir -p "$TARGET"

if [ -f nova.db ]; then
  cp nova.db "$TARGET/nova.db"
  echo "backed up nova.db"
else
  echo "no local nova.db found (skipped)"
fi

cp -R docs database "$TARGET/"
echo "backup written to $TARGET"
ls -la "$TARGET"
