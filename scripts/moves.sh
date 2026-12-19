#!/bin/bash
# Every leg Pinnacle or FanDuel rated at 3% or more before its game, placed or not: did the app then move
# toward it (green), away from it (red) or not at all (flat), and did the leg win? Free. Places nothing.
#   ./scripts/moves.sh
exec "$(dirname "$0")/picks.sh" --command=moves "$@"
