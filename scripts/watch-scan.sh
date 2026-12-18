#!/bin/bash
# Keeps scanning in the last stretch before the games, when lines move. Free. Places nothing.
# Lists the legs that pass every 5 minutes, for 60 minutes (NBA) or 90 (NFL), and stops as soon as 2 pass.
# The numbers are in config/strategy.yaml.
#   ./scripts/watch-scan.sh          NBA: start it about 1 hour before tip-off
#   ./scripts/watch-scan.sh --nfl    NFL: start it about 90 minutes before kickoff
exec "$(dirname "$0")/picks.sh" --command=slip --keep-watching "$@"
