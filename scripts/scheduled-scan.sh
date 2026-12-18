#!/bin/bash
# Run by the schedule (install-schedule.sh): lists the legs that pass for the NBA and the NFL, saves the list
# in reports/, and shows a Mac notification. Free.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p reports
report="reports/scan-$(date +%Y-%m-%d-%H%M).txt"
summary=()
: > "$report"
for sport in NBA NFL; do
  option=()
  [ "$sport" = NFL ] && option=(--nfl)
  output="$(./scripts/bet.sh ${option[@]+"${option[@]}"} 2>&1)"
  printf '%s\n%s\n\n' "$sport" "$output" >> "$report"
  count="$(printf '%s\n' "$output" | sed -nE 's/^LEGS THAT PASS THE RULES on [A-Za-z]+: ([0-9]+)\..*/\1/p')"
  summary+=("$sport ${count:-0} legs pass")
done
text="$(IFS=','; echo "${summary[*]}")"
osascript -e "display notification \"$text. See $report\" with title \"slip-scanner\"" || true
echo "$text: $report"
