# Plan

## Milestones

| # | Milestone | Contents | State |
|---|-----------|----------|-------|
| 1 | Foundations | Plan, README, math library with tests, database schema with migrations | Done |
| 2 | Collector | Odds provider interface, The Odds API, credit budget, snapshots to Postgres, CI, scheduled GitHub Action | Built; not scheduled yet |
| 3 | Pricer and board import | Fair probabilities from snapshots, board adapter interface, JSON and CSV adapters, name and stat matching | Not started |
| 4 | Slip builder | Payout and boost YAML (placeholders until verified), 2-7 leg search, EV ranking, correlation flags, stake sizing | Not started |
| 5 | Results log | Record and settle slips, hit rate by bucket, Brier score, ROI, closing line value | Not started |
| 6 | Alerts | ntfy or Telegram, chosen by env var | Not started |

Work stops after each milestone for review.

## Fixed rules

- No app logins, session tokens or automated bet placement. Slips are placed by hand.
- The odds provider sits behind an interface. Its API key comes from `.env`, which is git-ignored.
- Payout tables and boosts live in versioned YAML.
- Stakes are quarter Kelly, capped at 2% of bankroll.

## Conventions used by the math library

- A multiplier is the total returned per 1 staked, stake included. `6x` on a $10 slip returns $60.
- EV is net profit per 1 staked. `0.05` means +5%.
- The slip functions assume independent legs. They do not detect correlation; the slip builder must
  flag same-game and same-player legs before it uses them.
- Devigged probabilities describe the outcome given no push. This matters on whole-number lines.

## Decisions

- **Odds source:** The Odds API, free tier (500 credits a month), until the results log shows the edge is real.
  Moving to a paid plan is a config change.
- **Sportsbooks:** Pinnacle and FanDuel are both stored, at no extra credit cost. Fair probabilities come from
  Pinnacle, which the free tier returns NBA points props for.
- **Free sources:** FanDuel's website data (points, rebounds, assists and PRA) and the Underdog and
  PrizePicks boards, read without a login. The addresses are undocumented. PrizePicks is limited to standard lines.
- **Collection:** NBA props, pulled in the morning and again close to tip-off. Markets, books and schedule
  are configurable.
- **Snapshots:** partitioned by month.
- **Databases:** live data in Neon (free plan). Testing and analytics on a local Postgres.
- **Slip size:** 2 to 7 legs.
- **Break-even:** `(1/M)^(1/n)` is for all-or-nothing slips only. Flex break-even comes from the
  Poisson-binomial expected value.
- **Payout tables:** placeholders until verified by hand. The YAML must mark them as unverified.

## Open decisions

Needed before milestone 3:

1. When the app's line differs from the sportsbook's, is the leg skipped, or adjusted, and by what method?
2. Underdog's lines carry a payout multiplier for each side, which `board_line` stores. PrizePicks gives
   none, so its payouts have to come from the payout tables. Does Sleeper need anything else?
3. When FanDuel has a prop and Pinnacle does not, is the leg skipped or priced from FanDuel? Rebounds, assists and
   PRA are only collected from FanDuel, so skipping would leave them all unpriced.

Needed before milestone 4:

4. Should slips with correlated legs be left out of the ranking, or listed separately with a warning?
