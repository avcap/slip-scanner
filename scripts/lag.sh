#!/bin/bash
# The lag scan (founder, 2026-12-20: the only strategy checked). Lists the lag plays of the games that start
# in the next minutes: Underdog's number stood still since the early look (NBA 60 minutes, NFL 90 minutes
# before the start) while a book's number moved further from it and none moved back.
# Costs Odds API credits: about 110 per game (100 for the early look, 10 for the read now). It says how many
# are left. A game that has started cannot be scanned: Underdog leaves the feed.
#   ./scripts/lag.sh            NBA and NFL games that start in the next 30 minutes
#   ./scripts/lag.sh 15         ... in the next 15 minutes
#   ./scripts/lag.sh 30 list    only list those games. Free.
#   ./scripts/lag.sh 70 early   save the early look of those games from a read now: 10 credits a game, and
#                               the later scan of them then costs 10 instead of 110.
set -euo pipefail
cd "$(dirname "$0")/.."
minutes="${1:-30}"
mode="${2:-go}"
from="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
to="$(date -u -d "+${minutes} minutes" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v "+${minutes}M" +%Y-%m-%dT%H:%M:%SZ)"
for sport in basketball_nba americanfootball_nfl; do
  .venv/bin/python lag_play/lag.py "$sport" "$from" "$to" "$mode"
done
