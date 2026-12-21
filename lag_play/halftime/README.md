# The half-time lag scan

A test of the founder's theory (2026-12-20) that half-time is the best time to catch a lag: a book has
already moved its number for the second half and Underdog has not yet.

Underdog's free read shows nothing for a game in progress, so Underdog's numbers are copied from the
founder's own signed-in Chrome by a small add-on. The add-on only copies what the page already loads. It
never clicks, picks or places anything, and it sends nothing to Underdog.

## Set up, once, on the Mac

1. Open Chrome and go to `chrome://extensions`.
2. Turn on "Developer mode" (top right).
3. Press "Load unpacked" and choose the folder `lag_play/halftime/extension` of this repository.

## Each betting night

1. In a terminal in the repository: `./scripts/halftime.sh`
2. In Chrome, open Underdog, sign in, and leave the tab on the pick'em page.
3. Leave both open. At each half-time the scanner reloads the Underdog tab once, reads the books, and prints
   what it found in the terminal.
4. To scan a game yourself, press the add-on's icon in Chrome and then "Scan now" next to the game.

## What it costs

ESPN and the Underdog copy are free. Each look at the books costs 1 Odds API credit for each stat type: 5
credits a look with the five stat types. At the default of a look every 3 minutes (founder, 2026-12-20), a
half-time is about 25 credits a game. A run stops spending at 150 credits.

## What it saves

Everything goes to `lag_play/data/halftime/`, which is never committed:

- `underdog-*.json`: each Underdog page the add-on copied.
- `books-*.json`: each read of the books.
- `looks-*.jsonl`: Underdog's numbers and the books' main numbers side by side, one line a look.
- `plays-*.jsonl`: the lag plays it listed.

## Not yet proven

- It has run only against stand-ins of Underdog, ESPN and the books, never against the real signed-in page.
  The first real run shows whether Underdog offers props at half-time and whether the add-on sees them. The
  add-on's status page, http://127.0.0.1:8765/status, lists what the page loaded, to find the numbers if they
  arrive somewhere unexpected.
- The lag plays are not graded yet.
