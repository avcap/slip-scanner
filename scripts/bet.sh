#!/bin/bash
# The betting-day command. Free: reads Pinnacle and the app, never DraftKings. See RUNBOOK.md.
#   ./scripts/bet.sh                     list the NBA legs that pass the rules, numbered, and the best slips
#   ./scripts/bet.sh --nfl               the same for the NFL
#   ./scripts/bet.sh --legs 1,2 --payout 3.15 --balance 100 --stake 2
#                                        check a slip of those legs at the payout the app shows. Refused if it
#                                        breaks a rule. Add --wait to wait for a fresh Pinnacle price first.
#   ... --placed --funds cash            also save it as placed, to be graded after the games
exec "$(dirname "$0")/picks.sh" --command=slip "$@"
