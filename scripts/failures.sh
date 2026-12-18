#!/bin/bash
# Lists the newest reads that failed: when, which site, which game and why. Free: reads nothing new.
#   ./scripts/failures.sh            the newest 20
#   ./scripts/failures.sh --runs 50  more of them
exec "$(dirname "$0")/picks.sh" --command=failures "$@"
