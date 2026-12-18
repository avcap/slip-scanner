# TODO

Order, set on 2026-12-17: the scanner first, then past prices, then backups. Parked until the scanner is done: buying past
prices, moving the live database to the new storage design, and the nightly archive.

NFL support is built, and nothing else below is started. Facts were checked on 2026-12-17. No data plan is bought, and no
automatic schedule is turned on, without asking first.

## 1. Backtest the 3% rule on past prices

Does betting everything worth 3% or more at Pinnacle's fair price make money? The free datasets in
[docs/PLAN.md](docs/PLAN.md) could not settle it: about 4,300 bets are needed before luck alone is under 3%.

**The Odds API, historical player props.** Checked on its own pages, and with its free coverage lookups (one game per date):

- Player props go back to 3 May 2023, every 5 minutes, on paid plans only.
- Pinnacle and FanDuel have points, rebounds, assists and PRA in every NBA game looked at since May 2023, and passing,
  rushing and receiving yards and receptions in every NFL game since December 2023.
- **It has old Underdog and PrizePicks lines.** Both are there on 25 October 2024 and at every later date checked, and
  neither is there on 20 April 2024. DraftKings Pick6 and Betr were there in December 2025, ParlayPlay and Dabble in
  November 2026. It calls pick'em odds "indicative only", so compare some with the lines we collect ourselves.
- Cost: 10 credits per market per game per moment, for up to 10 books. Four markets for a whole NBA season (1,230 games) is
  about 49,000 credits at one moment per game. Plans: $30 for 20,000 credits a month, $59 for 100,000.

**BettingIsCool, Pinnacle only.** Player props with every price change and the settled result, but collected only since March
2026, and only on the Enterprise plan (€299 a month). Pinnacle's own history is not enough: the other side of each bet has to
come from somewhere else.

**Plan.** Backtest against FanDuel history, and keep building our own Underdog history. Underdog can be backtested from
October 2024 too, if the feed's history is bought and its payouts are known.

**To decide first:** whether to buy a month of history, and which one.

## 2. Rate bets when the lines differ

A bet is only rated when its line matches Pinnacle's. The others are just listed. Example: Pinnacle moves a receiver to 68
yards after a teammate is ruled out, while Underdog still shows 60. That gap is where the value is, and it is not rated.

Work out a sound way to rate these and pick the side, research how it is done, and propose it before rule 2 in
[docs/PLAN.md](docs/PLAN.md) changes. Ways to look at:

- **Pinnacle's alternate lines:** read the chance at 60 directly. On 17 December Pinnacle's page gave one line for each of its
  35 NBA props, so check whether it has alternates closer to the game, or for the NFL.
- **Another book's alternate lines,** shifted so that they agree with Pinnacle at Pinnacle's line.
- **A fitted distribution:** find the average that gives Pinnacle's fair chance at 68, then read the chance at 60 from the same
  curve. The curve and its spread differ by stat (yards, points, receptions) and by player, and come from past results.

Whichever it is: handle ties on whole-number lines, test it on past props with known results, and find how far from
Pinnacle's line it can still be trusted.

On the morning of 17 December, 13 of the 33 props that PrizePicks shared with Pinnacle had a different line. For Underdog and
FanDuel it was 1 of 35 each.

## 3. NFL support

Built on 2026-12-17: `picks.sh --nfl`, config in `config/nfl.yaml`, grading from ESPN. Left over:

- **Touchdowns:** Underdog and Sleeper offer anytime touchdowns, and Pinnacle has an over/under on total touchdowns. Check that they
  count the same ones, such as returns, before comparing. The sportsbooks only offer the over.
- **Never took a snap:** a player who dressed but did not play is graded as 0, and a sportsbook would void the bet.
- **Reading a whole week:** Pinnacle refused one request during the fourth full read within half an hour on 2026-12-17, and
  answered again seconds later. Find out how often a week of games can be read, before watching one live.
- **Injuries:** the inactives list comes out about 90 minutes before kickoff, and the scanner does not read it.

## 4. Run on its own

Including frequent checks in about the 90 minutes before each kickoff, when inactives drop and Pinnacle moves first.

Today the schedule reads each game twice: in the morning, and from 45 minutes before tip-off. What limits more often:

- **Neon's free plan** has 100 compute hours a month, or 400 hours awake. Checking all day, every day needs about 730. Only the
  90 minutes before each game fits.
- **GitHub's free plan** includes about 2,000 minutes a month in a private repository, and bills at least a minute per run. A
  check every 2 minutes for 5 hours a night is about 4,500, so it has to run somewhere else.
- **Pinnacle's page** is cached for about 15 minutes, so it can be late in exactly these 90 minutes. Measure that first.

**To decide first:** where it runs.
