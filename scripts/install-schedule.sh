#!/bin/bash
# Makes this Mac scan at 11:00 AM, 3:00 PM, 6:15 PM and 7:45 PM, and grade at 9:00 AM, every day. If the Mac is
# asleep then, macOS runs it on waking. Reports go to reports/. Free.
# To undo: ./scripts/install-schedule.sh --remove
set -euo pipefail
cd "$(dirname "$0")/.."

install() {
  local label=$1 script=$2 times=$3
  local plist="$HOME/Library/LaunchAgents/$label.plist" log="$HOME/Library/Logs/$label.log"
  mkdir -p "$(dirname "$plist")"
  rm -f "$plist"
  plutil -create xml1 "$plist"
  plutil -insert Label -string "$label" "$plist"
  plutil -insert ProgramArguments -json '[]' "$plist"
  plutil -insert ProgramArguments -string "$PWD/scripts/$script" -append "$plist"
  plutil -insert StartCalendarInterval -json "$times" "$plist"
  plutil -insert StandardOutPath -string "$log" "$plist"
  plutil -insert StandardErrorPath -string "$log" "$plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "$label: log $log"
}

remove() {
  local label=$1
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/$label.plist"
  echo "$label: removed"
}

if [ "${1:-}" = --remove ]; then
  remove slip-scanner.scan
  remove slip-scanner.morning
  exit 0
fi
install slip-scanner.scan scheduled-scan.sh \
  '[{"Hour": 11, "Minute": 0}, {"Hour": 15, "Minute": 0}, {"Hour": 18, "Minute": 15}, {"Hour": 19, "Minute": 45}]'
install slip-scanner.morning morning.sh '[{"Hour": 9, "Minute": 0}]'
