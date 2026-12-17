# slip-scanner

Finds positive-expected-value slips on DFS pick'em apps (Underdog, Sleeper, PrizePicks) and logs the
results, to measure whether the edge is real.

It compares each app's lines with fair probabilities derived from sharp sportsbook odds. It never logs in
to an app and never places a bet.

**Status:** the math library, database schema and odds collector exist. The board import, slip builder, results
log and alerts do not. See [docs/PLAN.md](docs/PLAN.md).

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
slip-scanner collect                        # pull what is due now
slip-scanner collect-boards                 # store the apps' current lines now; free
slip-scanner collect-now fanduel            # pull one source's next 24 hours now; free for fanduel
```

[config/collector.yaml](config/collector.yaml) sets the odds sources with their books and
markets, the apps, the schedule and the monthly credit limit.

`collect` can run as often as you like. Each run lists today's games, which is free, and pulls only the games that
are due and not yet pulled: once in the morning, and once shortly before that game's own tip-off. It exits with an
error if any game failed, and the next run retries it. Sources are pulled and stored separately, so one failing does
not stop the others.

**Sources.** `the_odds_api` uses your key and credits. `fanduel` reads FanDuel's prices for points, rebounds, assists
and points + rebounds + assists from the public address its website uses, with no login. FanDuel requires a state, and
the collector sends West Virginia, the one its website starts on. If FanDuel refuses a request, the run reports it and
does not try to get around it.

**App boards.** Each time `collect` has games due, it first stores the NBA board of every app under `apps`, so the
lines and the sportsbook prices are from about the same minute. Both apps are read from public addresses that need no
login. Like FanDuel's, these are undocumented and can change without notice; when one does, the run reports an error
and everything else is still collected.

- `underdog`: every line, with the payout multiplier of each side.
- `prizepicks`: standard lines only. PrizePicks gives no payout for its goblins and demons, so they cannot be priced.

**Credits.** With The Odds API, one game costs 1 credit per market per pull, for up to 10 books. With one market and two pulls, the
2026-27 NBA schedule needs at most 472 credits in a month (January, 236 games), so a second market does not fit the
free 500. Before each paid call the collector reads the month's usage from the API and stops short of
`monthly_credits`.

**Schedule.** `.github/workflows/collect.yml` runs it every 15 minutes from 10:07 to 22:52 New York time. To turn it
on, push the repo to GitHub, then:

1. Put the live database's connection string in `.env.neon`, which is git-ignored, and create its tables:

   ```sh
   DATABASE_URL="$(sed -n 's/^DATABASE_URL=//p' .env.neon)" alembic upgrade head
   ```

   Use the direct connection string, not the pooled one, because the collector holds a session lock.
2. Add the repository secrets `DATABASE_URL` and `ODDS_API_KEY`.
3. Set the repository variable `COLLECTOR_ENABLED` to `true`.

GitHub can delay or drop scheduled runs, so a pull can land later than planned or, rarely, be missed.

## Analytics

```sh
./scripts/refresh-analytics.sh
```

Replaces the local `slip_scanner` database with a fresh copy of the live one, whose connection string is in
`.env.neon`. It only reads from the live database, and a failed refresh leaves the previous copy in place. Keep your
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
| `collector_run` | Each pull: status, requests, credits, errors |
| `prop_snapshot` | Append-only odds history, partitioned by month (UTC) |
| `board_import`, `board_line` | App lines, with the payout multiplier of each side |
| `slip`, `slip_leg`, `slip_leg_quote` | Slips played, their legs, and the snapshots behind each price |

Snapshots and board lines point to an alias, not to a player. An unknown name is stored with no mapping, and
mapping it later fixes all its history with a one-row update.
