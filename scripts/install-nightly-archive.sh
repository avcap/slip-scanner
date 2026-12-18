#!/bin/bash
# Makes this Mac run archive.sh --delete every night at 5:00. If the Mac is asleep then, macOS runs it on waking.
# To undo: launchctl bootout gui/$(id -u)/slip-scanner.archive && rm ~/Library/LaunchAgents/slip-scanner.archive.plist
set -euo pipefail
cd "$(dirname "$0")/.."

label=slip-scanner.archive
plist="$HOME/Library/LaunchAgents/$label.plist"
log="$HOME/Library/Logs/$label.log"

mkdir -p "$(dirname "$plist")"
rm -f "$plist"
plutil -create xml1 "$plist"
plutil -insert Label -string "$label" "$plist"
plutil -insert ProgramArguments -json '[]' "$plist"
plutil -insert ProgramArguments -string "$PWD/scripts/archive.sh" -append "$plist"
plutil -insert ProgramArguments -string "--delete" -append "$plist"
plutil -insert StartCalendarInterval -json '{"Hour": 5, "Minute": 0}' "$plist"
plutil -insert StandardOutPath -string "$log" "$plist"
plutil -insert StandardErrorPath -string "$log" "$plist"

launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Runs every night at 5:00. Log: $log"
