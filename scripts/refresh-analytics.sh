#!/bin/bash
# Replaces the local slip_scanner database with a fresh copy of the live one. Only reads from the live database.
# The swap is one transaction, so if anything fails the previous copy is still there.
set -euo pipefail
cd "$(dirname "$0")/.."

# pg_dump refuses a server newer than itself, so prefer Postgres.app over an older one on the PATH.
PATH="/Applications/Postgres.app/Contents/Versions/latest/bin:$PATH"

live=$(sed -n 's/^DATABASE_URL=//p' .env.neon)
if [ -z "$live" ]; then
  echo "DATABASE_URL is empty in .env.neon" >&2
  exit 1
fi
copy=(--host=localhost --port=5432 --no-psqlrc --set=ON_ERROR_STOP=1)
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT

# Dump to a file first: a download that breaks halfway must not reach the copy.
pg_dump --no-owner --no-privileges --file="$dump" "$live"
# Neon tags every column with an internal pg_attver option, which standard Postgres rejects.
LC_ALL=C sed -i '' -E '/^ALTER TABLE ONLY [^ ]+ ALTER COLUMN [^ ]+ SET \(pg_attver=[0-9]+\);$/d' "$dump"

if [ -z "$(psql "${copy[@]}" -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'slip_scanner'")" ]; then
  createdb --host=localhost --port=5432 slip_scanner
fi
# The lock timeout stops a forgotten open transaction in another tool from blocking the refresh forever.
psql "${copy[@]}" -d slip_scanner --quiet --single-transaction --output=/dev/null \
  -c "SET lock_timeout = '30s'" \
  -c "SET client_min_messages = warning" \
  -c "DROP SCHEMA public CASCADE" \
  -c "CREATE SCHEMA public" \
  -f "$dump" \
  -c "ANALYZE"

psql "${copy[@]}" -d slip_scanner -At -c "
  SELECT 'slip_scanner refreshed: ' || count(*) || ' prices, latest '
         || coalesce(to_char(max(captured_at) AT TIME ZONE 'America/New_York', 'YYYY-MM-DD HH24:MI') || ' New York time', 'none')
  FROM prop_snapshot"
