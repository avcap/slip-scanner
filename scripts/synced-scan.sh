#!/bin/bash
# NOT USED since 2026-12-20: The Odds API read has every book at the same moment, and no free book is read.
# Reads FanDuel at the same moment as each new Pinnacle price, through the last stretch before the games, so
# the practice log can compare the two books' prices from the same moment. Free. Places nothing.
# Run it next to watch-scan.sh, which keeps reading the ordinary way. It numbers no legs: a slip is still
# listed and checked with bet.sh.
#   ./scripts/synced-scan.sh          NBA: start it about 1 hour before tip-off
#   ./scripts/synced-scan.sh --nfl    NFL: start it about 90 minutes before kickoff
exec "$(dirname "$0")/picks.sh" --command=synced "$@"
