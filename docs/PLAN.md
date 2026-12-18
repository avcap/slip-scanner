# Plan

## Milestones

| # | Milestone | Contents | State |
|---|-----------|----------|-------|
| 1 | Foundations | Plan, README, math library with tests, database schema with migrations | Done |
| 2 | Collector | Odds sources, app boards, credit budget, snapshots to Postgres, CI, GitHub Action | Built; GitHub's timer ran once, about 2 hours late |
| 3 | Line comparison | Match players, games and stats across sources; compare every book and app with the fair price; flag gaps with the side and where to place it; no-money practice log, graded each night | Built |
| 4 | Injuries and lineups | Official injury report, a free lineup source, status changes with times, flags on the affected props | Next. Free sources only |
| 5 | Matchup history | Player game logs and player-against-opponent history in Neon, shown next to each flag | Not started |
| 6 | Bet log | Every bet: book, line, price, stake, result. Return, hit rate by bucket, Brier score, closing line value | Not started |
| 7 | Slip builder | Payout and boost YAML (placeholders until verified), 2-7 leg search, EV ranking, correlation flags, stake sizing | Not started |
| 8 | Alerts | ntfy or Telegram, chosen by env var | Not started |

Milestones 3 to 6 are built in that order.

## What the sources gave on 2026-12-17

Checked with plain, logged-out requests.

| Source | Result |
|---|---|
| Official injury report (PDF) | Open. A new file every 15 minutes, about 5 seconds after the quarter hour |
| NBA.com stats, schedule, lineups and live scores | Refused or no answer. Not used |
| ESPN injuries, rosters, box scores, game logs | Open. Game logs go back to at least 2004-05 and name the opponent. Disney's terms ban automated reading |
| Rotowire lineup page | Open, with expected and confirmed lineups. Its terms ban automated reading |
| BetRivers (Kambi) and Bovada | Open. No player props posted yet for that night, so their format is unknown |
| Pinnacle's own site | Open. Listed no player props in the evening, then 46 for the next night at 1:44 AM. Now a free source |

FanDuel's and Underdog's terms also ban automated reading. PrizePicks' terms were not found. Decided on 2026-12-17, knowing
this: read the public pages, with no paid data and no new accounts. Sites that refuse a plain request, such as NBA.com, are
left alone.

Last night's Pinnacle and FanDuel points props: 83 in both, 55 on the same line. Between those, the middle gap in fair
chance was 1.2 points, and 7 were over 3 points. At FanDuel's prices, 7 of 110 sides were profitable by Pinnacle's fair
price, and 1 by more than 3%.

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
- **Free sources:** Pinnacle's and FanDuel's website data (points, rebounds, assists and PRA) and the Underdog,
  Sleeper and PrizePicks boards, read without a login. The addresses are undocumented. FanDuel is read as one US state.
  PrizePicks is limited to standard lines.
- **Collection:** NBA props, pulled in the morning and again close to tip-off. Markets, books and schedule
  are configurable.
- **Snapshots:** a price is saved only when it is new, changes or is taken down. Partitioned by month.
- **Databases:** live data in Neon (free plan), for 14 days after each game. A nightly job moves older rows to an archive on
  the Mac, and deletes them from Neon only after checking the copy. Testing and analytics on a local Postgres.
- **Slip size:** 2 to 7 legs.
- **Break-even:** `(1/M)^(1/n)` is for all-or-nothing slips only. Flex break-even comes from the
  Poisson-binomial expected value.
- **Payout tables:** placeholders until verified by hand. The YAML must mark them as unverified.

## Rules for the line comparison

Approved on 2026-12-17.

1. **Margin:** flag a bet worth at least 3% more than it costs at the fair price, using the lower of the multiplicative and
   power results. Kept in the config file. 3% is a starting guess: the backtest below could not settle it.
2. **Different lines:** give a percentage only when both lines are the same. List the others separately, with both lines.
3. **Same player:** same game, and the same name once accents, dots, apostrophes, hyphens, capitals and endings such as Jr.
   or III are ignored. Names that still do not match are listed, never guessed.
4. **Fresh prices:** compare only prices from the same run, and read the book again before flagging. On 2026-12-17 a
   PrizePicks line was stored at 9.5 and read 14 about 20 minutes later.

App picks get an edge from `config/payouts.yaml`, but are not flagged, because the payouts are placeholders until verified.
They are listed separately and marked as unchecked.

**Watching, not approved yet:** Underdog and Sleeper every 30 seconds and the rest every 2 minutes, the same 3% on two looks for
app picks, and a site left alone after three failures in a row.

**NFL**, approved on 2026-12-17: compare passing yards, completions, attempts, touchdowns and interceptions, rushing yards and
attempts, receptions, receiving yards, and field goals made. Anytime touchdowns are left out. A player who dressed and has no
stat counts as 0, and one who did not dress is void. DraftKings is read only when asked. What each site calls the stats is in
`STATS` in `matching.py`.

**Practice log**, also approved on 2026-12-17: every bet the tool rates is recorded without money, and graded each night. App picks
too, for the NBA and the NFL.

**Every game**, also approved on 2026-12-17: every NBA and NFL game the sites list is compared, not only the next 24 hours.
DraftKings costs credits, so it stays at 24 hours, and the command says the cost and asks first.

**Limit:** Pinnacle's public answers are cached for about 15 minutes. The second look always gets a new price from the
book, but it can get the same one from Pinnacle.

## Backtest on free past prices, 2026-12-17

Two public Kaggle datasets (CC BY 4.0), downloaded without an account: `minmaxer/pinnacle-player-props-results-nba-nhl` and
`andyt338/graded-player-props-mlb-nfl-23-sportsbooks`. All 122 NBA results compared with ESPN box scores matched.

- **Pinnacle on the NBA** (2,278 props, 24-31 October 2026): expected 48.4% overs, got 47.5%. Every price band was within luck.
- **Comparing prices works for avoiding bad bets** (baseball and football, prices within 60 minutes, fair price from the
  average of at least four other books): 26,563 bets rated 5% or more too expensive were expected to lose 9.0% and lost 9.2%.
- **The cut-off is not settled.** With prices within 15 minutes and odds from -200 to +200, cut-offs of 1, 2, 3, 4 and 5%
  returned +11, +1, 0, +5 and +21%, and the ranges all overlap. Wider time gaps gave returns far above what the prices
  promised, which points to stale prices that could not have been bet.
- **Pinnacle against the average of four or more other books** (398 props): no clear difference.
- About 4,300 bets are needed before luck alone is under 3%. On 300 bets it is about 11% either way.

The first dataset has Pinnacle rebounds, assists and PRA, first posted about 10 hours before tip at the median.

## Open decisions

1. When FanDuel has a prop and Pinnacle does not, is it skipped or priced from FanDuel? Skipped until decided.
2. Do the numbers in `config/payouts.yaml` match the apps? Needed before app picks can be flagged. Underdog's 4-pick Flex is
   left out, because the two projects the table comes from disagree on it. For Sleeper, check that two picks pay their
   multipliers multiplied together.

Needed before the slip builder:

3. When the app's line differs from the sportsbook's, is the leg skipped, or adjusted, and by what method? The comparison
   only lists them.
4. Should slips with correlated legs be left out of the ranking, or listed separately with a warning?
