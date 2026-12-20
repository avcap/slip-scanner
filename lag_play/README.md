# Lag Play

Read-only scripts and saved pulls from 20 Dec 2026. Nothing here writes to the database, places a bet or
changes the 15-minute scanner. The Odds API key is read from the project settings (`ODDS_API_KEY` in the
environment); it is never printed or saved. Every pull spends Odds API credits.

**None of this passes a leg.** A slip is placed only when `./scripts/bet.sh` prints OK TO PLACE (see RUNBOOK.md).
The rules below were built for looking and backtesting and are not yet approved by the founder as betting rules.

## The method

- **Main number**: for each book, the two-sided line priced closest to even (ties go to the lower line).
- **Gap**: a book's main number differs from Underdog's number. Books higher = OVER, books lower = UNDER.
  Props where books point opposite ways are dropped.
- **Lag Play (before the game)**: Underdog's number is unchanged between an early look (NFL 90 minutes, NBA 60
  minutes before the listed start) and a later look, while at least one gap book moved further to the gap side
  and none moved back.
- **Live gap (during the game)**: Underdog is not in the Odds API feed once a game starts, so the founder reads
  Underdog's numbers from the app and they are compared with fresh books. Fresh = updated within 5 minutes of
  the pull. Underdog's live numbers moved a lot within minutes on 20 Dec, so both sides must be read at the
  same moment.

## Files

- `lag.py` - pre-game Lag Play check. From the repo root:
  `.venv/bin/python lag_play/lag.py <sport> <fromZ> <toZ> list|go` (`list` is free, `go` pulls odds).
- `live.py` - live receiving yards and receptions for the eight 1 PM NFL games of 20 Dec, every book
  (64 credits a pull). The game list comes from the saved `data/*-now-1804.json` files.
- `filters.py` - the five-filter backtest of 6 and 13 Dec from the saved snapshots in `backtest/`:
  `.venv/bin/python lag_play/filters.py <output file>`.
- `data/` - raw saved pulls of 20 Dec (early snapshots, pre-game pulls, live pulls).
- `backtest/` - saved snapshots and graded legs for 6 and 13 Dec.
- `results/` - the printed results: `nfl-1pm*.txt` (pre-game Lag Play runs at 12:34, 1:00 and 1:04 PM ET),
  `live-*.txt` and `live-receiving-*.txt` (live pulls 1:20 to 1:44 PM ET), `backtest-filters.txt`.
