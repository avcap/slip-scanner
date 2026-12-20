#!/bin/bash
# TURNED OFF (founder, 2026-12-20): every scan is a full paid read of The Odds API, so the command refuses.
# It kept scanning in the last stretch before the games, when lines move. Places nothing.
# Lists the legs that pass every 5 minutes, for 60 minutes (NBA) or 90 (NFL). It never stops early.
# The numbers are in config/strategy.yaml.
#   ./scripts/watch-scan.sh          NBA: start it about 1 hour before tip-off
#   ./scripts/watch-scan.sh --nfl    NFL: start it about 90 minutes before kickoff
exec "$(dirname "$0")/picks.sh" --command=slip --keep-watching "$@"
