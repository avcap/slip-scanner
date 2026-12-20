#!/bin/bash
# The betting-day command. Reads six books from The Odds API and the app: about 10 credits per game of the
# next 24 hours at every run, and it says how many are left. See RUNBOOK.md.
#   ./scripts/bet.sh                     list the NBA legs that pass the rules, numbered, and the best slips
#   ./scripts/bet.sh --nfl               the same for the NFL
#   ./scripts/bet.sh --legs 1,2 --payout 3.15 --balance 100 --stake 2
#                                        check a slip of those legs at the payout the app shows. Refused if it
#                                        breaks a rule. Every check reads again, and costs the same.
#   ... --placed --funds cash            also save it as placed, to be graded after the games
exec "$(dirname "$0")/picks.sh" --command=slip "$@"
