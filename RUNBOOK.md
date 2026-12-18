# Betting-day runbook

Everything here is free: it reads Pinnacle, the apps and ESPN, never DraftKings. Run it in Terminal from
`~/slip-scanner`.

## The rules

The checker (`./scripts/bet.sh`) refuses any slip that breaks one. A Claude session gets them before every message
(`~/.claude/hooks/betting-rules.sh`).

1. **No estimates.** Every leg needs Pinnacle's price on the same line. A line Pinnacle doesn't price can't be a
   leg, however good it looks from game logs, injuries or anyone's read.
2. **Pinnacle's price is at most 5 minutes old** when the slip is checked.
3. **Every leg is worth 3% or more** at the app's multiplier.
4. **The whole slip is worth 3% or more** at the payout the app shows, boosts included.
5. **Stake: a quarter Kelly stake, never more than 2% of your app balance.** On $100 that is $2.00 at most.

The numbers are in `config/strategy.yaml`, plus `minimum_value: 0.03` in `config/collector.yaml` and
`config/nfl.yaml`.

## What you give on a betting day

1. Your app balance, in dollars.
2. The payout the app shows for the slip once the legs are in it, boosts included, like 3.15x.
3. Cash or bonus money.
4. The stake you want to play. The checker says the most it allows.

## The commands

| Step | Command |
|---|---|
| 1. See which legs pass, numbered, and the best slips | `./scripts/bet.sh` (NBA) or `./scripts/bet.sh --nfl` |
| 2. Put those legs in the app and read the payout it shows | in the app |
| 3. Check the slip right before placing it | `./scripts/bet.sh --legs 1,2 --payout 3.15 --balance 100 --stake 2 --wait` |
| 4. If it says OK TO PLACE, place it, then save it | same command plus `--placed --funds cash` |
| 5. The next morning, grade it and see the money | `./scripts/results.sh` |

- **NO BET** means fewer than 2 legs pass. Don't place anything that day.
- **REFUSED** lists every broken rule. Don't place that slip.
- `--wait`: Pinnacle's free prices update about every 15 minutes, so a price is often more than 5 minutes old. With
  `--wait`, the checker reads again every 2 minutes, for up to 20, until it is fresh.
- Add `--nfl` to steps 1, 3 and 4 for football.

## When

Pinnacle's player prices for a game go up overnight or in the morning. On Dec 17 they were up by 1:54 AM for two
NBA games and by 10:09 AM for the third.

| Day | Scan (`bet.sh`) | Check and place (`bet.sh --legs ... --wait`) |
|---|---|---|
| NBA, games at 7:00 to 7:30 PM | 11:00 AM, 3:00 PM, 6:15 PM | 6:15 to 6:50 PM |
| NFL Thursday or Monday, 8:15 PM | 11:00 AM, 7:45 PM | 7:45 to 8:05 PM |
| NFL Sunday, 1:00 PM games | 11:00 AM | 11:00 AM to 12:45 PM |
| NFL Sunday, 4:05 or 4:25 PM games | 3:00 PM | 3:00 to 3:55 PM |
| NFL Sunday night, 8:20 PM | 7:45 PM | 7:45 to 8:10 PM |
| Every morning | `./scripts/results.sh` at 9:00 AM | |

## From your phone

The same commands work in a Claude Code cloud session, with the Mac off. Open the Claude app, go to Code, pick
`avcap/slip-scanner` and the environment `slip-scanner`, then type what you want, for example:

- "Run ./scripts/bet.sh" (or "... --nfl")
- "Check legs 1,2 at a payout of 3.15, balance 100, stake 2, and wait for a fresh price"
- "It said OK. Save it as placed, cash"
- "Run ./scripts/results.sh"

In the cloud the database is Neon, and your Mac keeps a backup of it. A cloud session never upgrades Neon's tables
by itself: it stops and asks.

## What runs on its own

Once you say yes, `./scripts/install-schedule.sh` makes this Mac scan at 11:00 AM, 3:00 PM, 6:15 PM and 7:45 PM,
and grade at 9:00 AM, every day. Each run saves a report in `reports/` and shows a Mac notification such as
"NBA 2 legs pass, NFL 0 legs pass". It does not place or check slips: you do steps 2 to 4. To stop it:
`./scripts/install-schedule.sh --remove`.

- The Mac must be awake. A missed time runs when it wakes. Running with the Mac closed and alerts by Telegram
  is the next piece, not built yet.
- Every pick the scanner rates goes into the practice log and is graded from ESPN, so it shows over a few hundred
  picks whether the edge is real: `./scripts/picks.sh --command=practice`.
- A placed slip is settled when its games are graded: every leg hit wins, a missed leg loses. A push or a void is
  left for you to look at in the app.

## Not handled

- Bets during a game: no free source has live player prices.
- Legs Pinnacle doesn't price, like fumbles, longest catch or anytime touchdowns. By rule 1 they are not legs.
- Flex slips: the checker only does all-or-nothing slips.
- The app's payout table is still unchecked by you. The check uses the payout the app shows, so a wrong table can
  only make the suggested slips look better or worse than the app's real payout.
- Tonight's two slips (Dec 17) are in `bets/placed_slips.yaml`, to be graded by hand.
