#!/bin/bash
# Reads the prices of every game and lists the best picks, over or under, with their edge. Sets itself up the
# first time. Every source now costs credits (founder, 2026-12-20), so it reads only with --draftkings, which
# says the cost and asks first.
#   --nfl         NFL instead of NBA
#   --today       only games in the next 24 hours. Faster: every NFL game of a week takes about 3 minutes.
#   --draftkings  read The Odds API, for games in the next 24 hours: 10 credits per game. Says what it will cost
#                 first, and asks.
#   --all         every pick
#   --watch       turned off: it read every book every 2 minutes, and every read now costs credits.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${SLIP_SCANNER_CLOUD:-}" = 1 ]; then
  # The cloud copy, set up by .claude/hooks/session-start.sh: the database is Neon, from the cloud environment's
  # settings. Its tables are never upgraded from here: that changes the live database, so it is asked first.
  if [ -z "${DATABASE_URL:-}" ]; then
    echo "DATABASE_URL is not set in the cloud environment" >&2
    exit 1
  fi
  if [ ! -e .venv/ready ]; then
    CLAUDE_PROJECT_DIR="$PWD" bash .claude/hooks/session-start.sh
  fi
  if [ ! -e .venv/ready ]; then
    echo "The scanner is not installed in this session; see the message above." >&2
    exit 1
  fi
  if ! current="$(.venv/bin/alembic current 2>/dev/null)"; then
    echo "Could not reach the database. Check the cloud environment's network access." >&2
    exit 1
  fi
  current="${current%% *}"
  head="$(.venv/bin/alembic heads 2>/dev/null)"
  head="${head%% *}"
  if [ "$current" != "$head" ]; then
    echo "Neon's tables are at version ${current:-none} and this code needs $head." \
      "Ask the founder before upgrading them." >&2
    exit 1
  fi
else
  # Only ever a database on this Mac, so this cannot change the live one.
  unset DATABASE_URL
  if ! grep -Eq '^DATABASE_URL=[^/]*//([^/@]*@)?(localhost|127\.0\.0\.1)[:/]' .env; then
    echo "DATABASE_URL in .env is not a database on this Mac" >&2
    exit 1
  fi
  if [ ! -e .venv/ready ] || [ pyproject.toml -nt .venv/ready ]; then
    echo "Setting up..."
    "$(command -v python3.12 || echo "$HOME/.local/bin/python3.12")" -m venv .venv
    .venv/bin/pip install --quiet --editable '.[dev]'
    touch .venv/ready
  fi
  .venv/bin/alembic upgrade head 2>/dev/null || .venv/bin/alembic upgrade head
fi

command=compare
options=()
for option in "$@"; do
  case "$option" in
    --watch) command=watch ;;
    --nfl) options+=(--config config/nfl.yaml) ;;
    --draftkings) options+=(--credits) ;;
    --command=*) command="${option#--command=}" ;;
    *) options+=("$option") ;;
  esac
done
exec .venv/bin/slip-scanner "$command" ${options[@]+"${options[@]}"}
