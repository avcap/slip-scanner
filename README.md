# slip-scanner

> **Since 2026-12-20** prices come from The Odds API, which costs credits: six books in one read (Pinnacle,
> BetRivers, BetMGM, Bovada, Hard Rock, BetOnline), about 10 credits per game. Pinnacle's and FanDuel's own free
> sites are no longer read, and the commands that read every few minutes (`--watch`, `--keep-watching`, `--wait`,
> `synced`) are turned off. Each game is logged twice: about an hour before it starts (90 minutes for the NFL) and
> in its last 5 minutes. RUNBOOK.md is up to date; the parts below that call a read free describe the old sources.

Finds positive-expected-value slips on DFS pick'em apps (Underdog, Sleeper, PrizePicks) and logs the
results, to measure whether the edge is real.

It compares each app's lines with fair probabilities derived from sharp sportsbook odds. It never logs in
to an app and never places a bet.

**Status:** the math library, database schema, odds collector, line comparison, practice log, slip checker and the
log of placed slips exist. Injuries and lineups, matchup history and phone alerts do not. See
[docs/PLAN.md](docs/PLAN.md).

**On a betting day, follow [RUNBOOK.md](RUNBOOK.md):** `./scripts/bet.sh` lists the legs that pass the betting
rules, and refuses any slip that breaks one.

## Tonight's picks

```sh
./scripts/picks.sh         # the best picks of every game the sites list, over or under, with their edge
./scripts/picks.sh --today # only games in the next 24 hours, which is faster before a kickoff
./scripts/picks.sh --all   # every pick
./scripts/picks.sh --watch # keep reading until Ctrl-C, and say what moved and what became worth it
./scripts/picks.sh --nfl   # NFL instead of NBA, also with --all or --watch
./scripts/picks.sh --nfl --draftkings # also DraftKings, for 10 of the 500 free monthly credits per game; asks first
```

Reads Pinnacle, FanDuel, Underdog, Sleeper and PrizePicks now, and takes about 30 seconds. It is free and places no bets. The first
run installs the scanner into `.venv`. It needs `.env` with a database on this Mac, and refuses any other. Nothing refreshes
by itself, so run it again just before betting: prices move, and Pinnacle adds games and players during the day.

- **Edge** is the average profit per $1 if Pinnacle's fair chance is right. **Needs** is the chance at which a pick breaks even.
- **Worth it** is the list at the top: an edge of 3% or more, on two looks. It can be empty.
- **Watching** reads Underdog and Sleeper every 30 seconds, and everything every 2 minutes. `MOVED` is a line that changed,
  with Pinnacle's line next to it. `WORTH IT` reached 3% on two looks. `UNCHECKED` did too, but only if the app's payouts in
  `config/payouts.yaml` are right. `GONE` is no longer worth it. A site that fails three times in a row is left alone.
- Pinnacle's price can be 15 minutes old, so a pick can look good only because the app reacted to news first. The age is
  shown with each alert.
- It does not know about injuries yet, so check that the player is playing.

**NFL.** Settings are in [config/nfl.yaml](config/nfl.yaml). It compares passing yards, completions, attempts, touchdowns and
interceptions, rushing yards and attempts, receptions, receiving yards, and field goals made. FanDuel only has the yards,
receptions and passing touchdowns. Anytime touchdowns are left out. DraftKings' own site refuses to be read by a program, so its
prices come from The Odds API. Its second look costs 1 credit per stat, and `--watch` never reads it. It is
only read for games in the next 24 hours, because a full week is 16 games, or 160 credits. Everything else is read for every game
the sites list, which takes about 3 minutes for an NFL week. On 2026-12-17 Pinnacle refused one request in the middle of such a
read, after several in a row. A refused site is not asked again in that run, so its other games are left out.

## Setup

Needs Python 3.12 and Postgres 18. `docker compose up -d` starts a local Postgres; to use one you already have,
skip that line and set `DATABASE_URL` in `.env`.

```sh
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
docker compose up -d
alembic upgrade head
```

Then add your key from [The Odds API](https://the-odds-api.com) to `.env` as `ODDS_API_KEY`.

## Collector

```sh
slip-scanner check-books pinnacle fanduel   # which books The Odds API returns props for; at most 1 credit each
slip-scanner collect --dry-run              # what is due now; free
slip-scanner collect                        # pull what is due now, and compare it
slip-scanner collect-boards                 # store the apps' current lines now; free
slip-scanner collect-now fanduel            # pull one source's next 24 hours now; free for fanduel and pinnacle
slip-scanner compare                        # what picks.sh runs: read every free source now, and list the picks; free
slip-scanner grade                          # grade the practice log's finished games; free
slip-scanner practice                       # how the ratings have held up
```

[config/collector.yaml](config/collector.yaml) sets the odds sources with their books and
markets, the apps, the schedule and the monthly credit limit.

`collect` can run as often as you like. Each run lists today's games, which is free, and pulls only the games that
are due and not yet pulled: once in the morning, and once shortly before that game's own tip-off. It exits with an
error if any game failed, and the next run retries it. Sources are pulled and stored separately, so one failing does
not stop the others. Books post a game's props at different times, so when one free source gets a game, the free
sources that already had it read it again in the same run.

**Sources.** `the_odds_api` uses your key and credits, and since 2026-12-18 only `config/nfl.yaml` has it, for
DraftKings: the NBA is read for free. `fanduel` and `pinnacle` read points, rebounds, assists and
points + rebounds + assists from the public addresses those websites use, with no login. FanDuel requires a state, and
the collector sends one US state. Pinnacle's answers are cached for about 15 minutes, so each price is stored with the
time Pinnacle last refreshed it. If a site refuses a request, the run reports it and does not try to get around it.

**App boards.** Each time `collect` has games due, it first stores the NBA board of every app under `apps`, so the
lines and the sportsbook prices are from about the same minute. The apps are read from public addresses that need no
login. Like FanDuel's, these are undocumented and can change without notice; when one does, the run reports an error
and everything else is still collected.

- `underdog`: every line, with the payout multiplier of each side.
- `sleeper`: every over/under on a player, with what each side pays by itself, like 1.78x. Team codes are matched to team
  names by a list in `collector/sleeper.py`.
- `prizepicks`: standard lines only. PrizePicks gives no payout for its goblins and demons, so they cannot be priced.

**What is saved.** Every reading is compared with the last saved price of each line, and a row is added only when the line
is new, its price changed, or it was taken down. So the price at any moment is the latest row at that moment. Every reading
of a game is logged in `game_read`, and of an app's board in `board_import`, so it is always known when a price was last
confirmed. The comparison works with everything that was just read, changed or not.

**Credits.** The NBA config has no source that charges now, so this applies only if one is added back. With The Odds API, one game costs 1 credit per market per pull, for up to 10 books. With one market and two pulls, the
2026-27 NBA schedule needs at most 472 credits in a month (January, 236 games), so a second market does not fit the
free 500. Before each paid call the collector reads the month's usage from the API and stops short of
`monthly_credits`.

**Schedule.** `.github/workflows/collect.yml` runs it every 15 minutes from 10:07 to 22:52 New York time, and grades the
practice log at 3:30. To turn it on, push the repo to GitHub, then:

1. Put the live database's connection string in `.env.neon`, which is git-ignored, and create its tables:

   ```sh
   DATABASE_URL="$(sed -n 's/^DATABASE_URL=//p' .env.neon)" alembic upgrade head
   ```

   Use the direct connection string, not the pooled one, because the collector holds a session lock.
2. Add the repository secrets `DATABASE_URL` and `ODDS_API_KEY`.
3. Set the repository variable `COLLECTOR_ENABLED` to `true`.

GitHub can delay or drop scheduled runs, so a pull can land later than planned or, rarely, be missed.

## Line comparison

Each pull is compared straight away. Pinnacle's price, without its margin, is taken as the true chance, and every other
book's price for the same bet is measured against it. `comparison` in the config sets the book and the cut-off.

- **Worth it:** a bet is flagged when it is worth at least 3% more than it costs, by the lower of the two devig methods.
- **Same line only:** a percentage is given only when both books have the same line. Others are listed with both lines.
- **Same player:** same game, and the same name once accents, dots, apostrophes, hyphens, capitals and endings such as
  Jr. are ignored. Names without a match are listed, never guessed.
- **Checked twice:** only prices from the same run are compared. Before flagging, the book and Pinnacle are both read
  again, and the bet has to reach the cut-off both times. Because of Pinnacle's cache, its second price can be the same
  answer as the first. The output says how old it was.

**Pick'em apps.** A pick only pays as part of an entry, so its edge is its fair chance against the chance each pick of the
app's easiest entry needs to break even. Payouts are in [config/payouts.yaml](config/payouts.yaml), which you edit.
All three apps are marked as unchecked until you set `verified: true`. PrizePicks' numbers come from its website, and
Underdog's from two public projects that agree. Sleeper has no table: every pick shows its own payout, and an entry pays them
multiplied together. An edge holds only for the entry it names, and only if the other picks in it are as good. App picks have
their own list below the one at the top, after one look.

## Practice log

Every rating is stored in `practice_bet`, flagged or not, with the two prices behind it. A bet gets a new rating only when
one of those prices has changed. No money is involved. `grade`
settles the finished games from ESPN's box scores: won, lost, push, or void when the player did not play or the game was
called off. A player ESPN does not have is marked `not_found` and reported. Games without a final score stay pending.

In the NFL, a player who played without a catch or a carry counts as 0. ESPN's list for the game says who dressed. A player who
dressed but never took a snap can look the same as one who played, and a sportsbook would void that bet.

`practice` groups the graded bets by what they were rated, and shows the promised return, the actual one, and how much
of the difference could be luck. Each bet counts once, at its last rating. Bets on one game rise and fall together, so
the range for luck counts games, not bets, and means little until there are dozens of them.

App picks go into `practice_pick`, with the app's line and Pinnacle's price, and are graded by the same rules. Only the listed side
is logged. An app pays per entry, so a pick has no profit of its own. `practice` shows how often the picks should have won, did
win, and had to win. That last number is only as good as the payouts in `config/payouts.yaml`.

## Archive

The live database keeps a game's rows for 14 days after it starts (`storage` in the config). Older ones move to
`slip_scanner_archive`, a Postgres database on the Mac.

```sh
./scripts/archive.sh            # copy the old rows and check the copy; deletes nothing
./scripts/archive.sh --delete   # then delete the rows that match from the live database
./scripts/install-nightly-archive.sh   # run the second one every night at 5:00
```

Every row is read back from the archive and compared with the live one before it is deleted, a few thousand at a time. If
anything differs, it stops there, reports an error, and the rest stays in the live database. Each run moves everything that
is old by then, so a night the Mac was asleep is made up by the next run. Bets that are still waiting for a result stay,
with their prices, and so does everything a real slip points to.

Both databases need the same migrations: the script updates the archive, and refuses to run if the live one is behind. It
needs the environment from [Setup](#setup) in `.venv`. Once rows are deleted from the live database, **the archive is their
only copy**, so include it in the Mac's backups.

**Size.** Prices were recorded every 2 minutes for 25 minutes on the morning of 2026-12-17. At that pace, checking every 2
minutes for 10 hours adds about 12 MB on a day with 7 or 8 games, so 14 days take about 180 MB of Neon's 1 GB. Saving every
price every time would add about 180 MB a day. The last hour before tip-off was not measured, and is likely to be busier; up
to about 70 MB a day fits.

`slip-scanner practice` reads both databases when `ARCHIVE_DATABASE_URL` is set:

```sh
DATABASE_URL="$(sed -n 's/^DATABASE_URL=//p' .env.neon)" \
  ARCHIVE_DATABASE_URL=postgresql://localhost:5432/slip_scanner_archive slip-scanner practice
```

## Analytics

```sh
./scripts/refresh-analytics.sh
```

Replaces the local `slip_scanner` database with a fresh copy of the live one, so with the last two weeks. Older rows are in
the archive, which this never touches. The live connection string is in `.env.neon`. It only reads from the live database, and a failed refresh leaves the previous copy in place. Keep your
own analysis tables in another database, because each refresh drops everything in this one's `public` schema. Runs on
macOS and needs a local Postgres on port 5432, at the live database's major version or newer.

## Tests

```sh
pytest
```

The database tests drop every table, so they need their own database. They are skipped unless
`TEST_DATABASE_URL` is set, and they refuse any database whose name does not end in `_test`.

```sh
docker compose exec db createdb -U slip slip_scanner_test
TEST_DATABASE_URL=postgresql+psycopg://slip:slip@localhost:5433/slip_scanner_test pytest
```

## Math library

`slip_scanner.pricing` is pure Python with no I/O.

| Function | Purpose |
|----------|---------|
| `american_to_decimal`, `american_to_implied` | Odds conversion |
| `devig(over, under, method)` | Fair probabilities from a two-sided price, `multiplicative` or `power` |
| `break_even_probability(multiplier, legs)` | `(1/M)^(1/n)`, all-or-nothing slips only |
| `flex_break_even_probability(schedule)` | Per-leg probability where the Poisson-binomial EV is zero |
| `hit_distribution(probs)` | Poisson-binomial distribution of legs hit |
| `PayoutSchedule` | Multiplier by number of legs hit, all-or-nothing or flex |
| `expected_value(probs, schedule)` | Net EV per 1 staked |
| `full_kelly`, `stake_fraction` | Kelly for any payout schedule; quarter Kelly capped at 2% |

## Schema

| Table | Holds |
|-------|-------|
| `source` | Odds providers and pick'em apps |
| `sportsbook`, `game`, `player`, `stat_type` | Reference data |
| `player_alias`, `stat_alias` | Each source's spelling, mapped to a player or stat type |
| `collector_run`, `game_read` | Each pull: status, requests, credits, errors; and when it read each game |
| `prop_snapshot` | Odds history: a row per change. Append-only, partitioned by month (UTC) |
| `practice_bet` | Every rated bet, the two snapshots behind it, and its result |
| `practice_pick` | Every listed app pick, its line and fair price, and its result |
| `board_import`, `board_line` | Each reading of an app's board, and its line history: a row per change |
| `slip`, `slip_leg`, `slip_leg_quote` | Slips played, their legs, and the snapshots behind each price |

Snapshots and board lines point to an alias, not to a player. An unknown name is stored with no mapping, and
mapping it later fixes all its history with a one-row update.
