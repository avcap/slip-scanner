#!/bin/bash
# Copies the live database's old rows to the archive on this Mac, and checks that the copy is the same.
# With --delete, it then deletes those rows from the live database.
set -euo pipefail
cd "$(dirname "$0")/.."

PATH="/Applications/Postgres.app/Contents/Versions/latest/bin:$PWD/.venv/bin:$PATH"
name=slip_scanner_archive

live=$(sed -n 's/^DATABASE_URL=//p' .env.neon)
if [ -z "$live" ]; then
  echo "DATABASE_URL is empty in .env.neon" >&2
  exit 1
fi
export ARCHIVE_DATABASE_URL="postgresql://localhost:5432/$name"

date
if [ -z "$(psql --host=localhost --port=5432 --no-psqlrc -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$name'")" ]; then
  createdb --host=localhost --port=5432 "$name"
fi
DATABASE_URL="$ARCHIVE_DATABASE_URL" alembic upgrade head
DATABASE_URL="$live" slip-scanner archive "$@"
