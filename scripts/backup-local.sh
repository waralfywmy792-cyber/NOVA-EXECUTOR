#!/usr/bin/env bash
# Local backup of the development SQLite database and docs.
# Copies only; never deletes or overwrites an existing backup, and never
# prints file contents (the database may contain user data).
set -euo pipefail

cd "$(dirname "$0")/.."
DEST="${1:-backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
TARGET="$DEST/vax-backup-$STAMP"

if [ -e "$TARGET" ]; then
  echo "refusing to overwrite existing backup: $TARGET" >&2
  exit 1
fi
mkdir -p "$TARGET"

if [ -f vax.db ]; then
  cp vax.db "$TARGET/vax.db"
  echo "backed up vax.db"
else
  echo "no local vax.db found (skipped)"
fi

cp -R docs database "$TARGET/"
echo "backup written to $TARGET"
ls -la "$TARGET"
