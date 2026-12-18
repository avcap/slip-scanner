#!/bin/bash
# Run by the schedule (install-schedule.sh) every morning: grades yesterday's games, shows your slips and the
# practice log, saves it all in reports/, and shows a Mac notification. Free.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p reports
report="reports/morning-$(date +%Y-%m-%d).txt"
{ ./scripts/results.sh 2>&1; echo; ./scripts/picks.sh --command=practice 2>&1; } > "$report"
summary="$(grep -E '^(Settled|PLACED SLIPS)' "$report" | paste -sd ';' -)"
osascript -e "display notification \"${summary:-graded} - see $report\" with title \"slip-scanner\"" || true
echo "$report"
