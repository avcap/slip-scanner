#!/bin/bash
# Every book's number for Underdog's lines, side by side: Pinnacle and FanDuel, and the shown-only books of
# config/strategy.yaml (DraftKings, BetMGM and others), read from The Odds API. COSTS CREDITS: 10 per game.
# It says the cost and asks before reading. The shown-only books never pass a leg; a slip is still listed and
# checked with bet.sh. Every book's number is saved, so the nightly grading shows how each book does.
#   ./scripts/books.sh --nfl --hours 2     NFL games that start in the next 2 hours
exec "$(dirname "$0")/picks.sh" --command=books "$@"
