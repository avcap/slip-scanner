#!/bin/bash
# Each book's number beside the app's, for every prop both carry: same or different, and when it is different,
# did the side the book's number points to win? Kept apart from the 3% flags. Free. Places nothing.
#   ./scripts/gaps.sh
exec "$(dirname "$0")/picks.sh" --command=gaps "$@"
