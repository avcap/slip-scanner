# slip-scanner

Finds positive-expected-value slips on DFS pick'em apps (Underdog, Sleeper, PrizePicks) and logs the
results, to measure whether the edge is real.

It compares each app's lines with fair probabilities derived from sharp sportsbook odds. It never logs in
to an app and never places a bet.

**Status:** the math library and the database schema exist. The collector, board import, slip builder,
results log and alerts do not. See [docs/PLAN.md](docs/PLAN.md).

## Setup

Needs Python 3.12 and Postgres. `docker compose up -d` starts a local Postgres.

```sh
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
docker compose up -d
alembic upgrade head
```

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
| `collector_run`, `prop_snapshot` | Append-only odds history, partitioned by month (UTC) |
| `board_import`, `board_line` | Imported app lines |
| `slip`, `slip_leg`, `slip_leg_quote` | Slips played, their legs, and the snapshots behind each price |

Snapshots and board lines point to an alias, not to a player. An unknown name is stored with no mapping, and
mapping it later fixes all its history with a one-row update.
