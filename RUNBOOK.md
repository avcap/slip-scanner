# Betting-day runbook

Everything here is free: it reads Pinnacle, FanDuel, the apps and ESPN, never DraftKings. Run it in Terminal from
`~/slip-scanner`.

## The rules

The checker (`./scripts/bet.sh`) refuses any slip that breaks one. A Claude session gets them before every message
(`~/.claude/hooks/betting-rules.sh`), in this folder only.

1. **No estimates.** Every leg needs Pinnacle's or FanDuel's price on the same line. A line neither prices can't
   be a leg, however good it looks from game logs, injuries or anyone's read.
2. **Only a price at most 5 minutes old counts** when the slip is checked.
3. **Every leg is worth 3% or more** at the app's multiplier, by Pinnacle or by FanDuel. One of them with a price
   that counts is enough. Each leg says which book passed it: Pinnacle, FanDuel or both, with both books' numbers
   and how old each price is. The slip record and the grading keep that, so each book's results add up by itself.
4. **The whole slip is worth 3% or more** at the payout the app shows, boosts included. Each leg counts at the
   chance of the book that passed it, and at the lower of the two if both did.
5. **Stake: a quarter Kelly stake, never more than 2% of your app balance, and never more than $5 on one slip.**
   On $100 that is $2.00 at most.

The numbers and the two books are in `config/strategy.yaml`, plus `minimum_value: 0.03` in `config/collector.yaml` and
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
| Any time: see which reads failed, and why | `./scripts/failures.sh` |

- **NO BET** means fewer than 2 legs pass. Don't place anything that day.
- **REFUSED** lists every broken rule. Don't place that slip.
- `--wait`: Pinnacle's free prices update about every 15 minutes, so its price is often more than 5 minutes old.
  FanDuel's is read as you run the command. If a leg is only worth it by a price that is too old, `--wait` reads
  again every 2 minutes, for up to 20, until one is fresh.
- Add `--nfl` to steps 1, 3 and 4 for football.

## When

**Scan for a slip to place about 1 hour before an NBA tip-off, and about 90 minutes before an NFL kickoff**
(founder, 2026-12-18). That is when lineups and injury news settle. An earlier scan is for looking only. Say
"scan", or run `./scripts/scheduled-scan.sh`. The checker does not enforce the timing; it is yours to keep.

**Lines move most in that last stretch, so keep watching through it:** `./scripts/watch-scan.sh` (NBA) or
`./scripts/watch-scan.sh --nfl`. Start it once, at about the 1 hour or 90 minute mark. It scans every 5 minutes,
for 60 minutes (NBA) or 90 (NFL), and shows the list with its time at every scan. It never stops early,
because lines keep moving. It places nothing and is free. Then check the slip with `./scripts/bet.sh --legs ...` as always.

The times in the table below were a first guess and are older than that rule.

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

- "Run ./scripts/bet.sh" (or "... --nfl"): one scan now, for one sport
- "Run ./scripts/scheduled-scan.sh": one scan now of the NBA and the NFL together, saved in `reports/`
- "Run ./scripts/watch-scan.sh" (or "... --nfl"): keep scanning every 5 minutes for the hour (90 minutes for
  the NFL), listing the legs that pass each time
- "Check legs 1,2 at a payout of 3.15, balance 100, stake 2, and wait for a fresh price"
- "It said OK. Save it as placed, cash"
- "Run ./scripts/results.sh"
- "Run ./scripts/failures.sh": which reads failed, and why

In the cloud the database is Neon, and your Mac keeps a backup of it. A cloud session never upgrades Neon's tables
by itself: it stops and asks.

## The daily schedule on this Mac

| What | Command |
|---|---|
| Switch the daily schedule on | `./scripts/install-schedule.sh` |
| Switch it off | `./scripts/install-schedule.sh --remove` |
| Run one scan right now, NBA and NFL | `./scripts/scheduled-scan.sh` |
| Run the morning grading right now | `./scripts/morning.sh` |

Switched on, this Mac scans at 11:00 AM, 3:00 PM, 6:15 PM and 7:45 PM, and grades at 9:00 AM, every day. Each run
saves a report in `reports/` and shows a Mac notification such as "NBA 2 legs pass, NFL 0 legs pass". It does not
place or check slips: you do steps 2 to 4.

- The Mac must be awake. A missed time runs when it wakes. Running with the Mac closed and alerts by Telegram
  is the next piece, not built yet.
- Every pick the scanner rates goes into the practice log and is graded from ESPN, so it shows over a few hundred
  picks whether the edge is real: `./scripts/picks.sh --command=practice`.
- Every leg Pinnacle or FanDuel rates at 3% or more before its game is flagged, placed or not, and marked by what
  the app does next: green when the app moves toward it (its line moves that way, or that side's payout is cut
  or taken down), red when it moves away, flat when it does not move. `./scripts/moves.sh` shows how often the
  app followed the flag and how each kind came out. It is marked every night after the grading.
- A separate test, not mixed with the 3% flags: every prop where a book's number differs from the app's is logged
  for each book by itself (Pinnacle, FanDuel and each book read from The Odds API), with the side the book's
  number points to: under when the app's number is higher, over when it is lower. `./scripts/gaps.sh` shows how
  often each book has the app's number, and how that side came out. It is graded every night. It uses the
  numbers as they last stood before the game, and for a book with several numbers, the one priced closest to even.
- `./scripts/books.sh --nfl --hours 2` shows every book's number side by side for Underdog's lines: Pinnacle and
  FanDuel, and eight more read from The Odds API (DraftKings, BetMGM, ESPN Bet, Hard Rock, Bovada, BetOnline,
  BetRivers, Bally Bet). It costs 10 credits per game, says the cost and asks first, and runs only when you run
  it. Those eight are shown only: they never pass a leg, and a slip is still listed and checked with `bet.sh`.
  Each book's numbers are saved, so `./scripts/picks.sh --command=practice` shows how each book does once graded.
- A placed slip is settled when its games are graded: every leg hit wins, a missed leg loses. A push or a void is
  left for you to look at in the app.

## Not handled

- Bets during a game: no free source has live player prices.
- Legs neither Pinnacle nor FanDuel prices here, like fumbles, longest catch or anytime touchdowns. By rule 1 they
  are not legs.
- Flex slips: the checker only does all-or-nothing slips.
- The app's payout table is still unchecked by you. The check uses the payout the app shows, so a wrong table can
  only make the suggested slips look better or worse than the app's real payout.
- Tonight's two slips (Dec 17) are in `bets/placed_slips.yaml`, to be graded by hand.
