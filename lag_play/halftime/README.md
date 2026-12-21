# The half-time lag scan

A test of the founder's theory (2026-12-20) that half-time is the best time to catch a lag: a book has
already moved its number for the second half and Underdog has not yet.

Underdog's free read shows nothing for a game in progress, so Underdog's numbers are copied from the
founder's own signed-in Chrome by a small add-on. The add-on copies what the page already loads, and at
half-time it shows the game's own page in one Underdog tab, because Underdog shows the props of a game in
progress one game a page. That is a change of the tab's address and nothing else: it never clicks, picks or
places anything, and it sends nothing to Underdog.

## Set up, once, on the Mac

1. Open Chrome and go to `chrome://extensions`.
2. Turn on "Developer mode" (top right).
3. Press "Load unpacked" and choose the folder `lag_play/halftime/extension` of this repository.

After any change to the add-on's files: press the reload arrow on its card at `chrome://extensions` (the card
shows the version, now 1.1), then reload each open Underdog tab. The scanner says so when the add-on in
Chrome is an older one.

## Each betting night

1. In a terminal in the repository: `./scripts/halftime.sh`
2. In Chrome, open Underdog, sign in, and leave a tab on it.
3. Leave both open. At each half-time the scanner has the add-on show that game's own page, waits up to 45
   seconds for the copy, reads the books, and prints what it found in the terminal.
4. To scan a game yourself, press the add-on's icon in Chrome and then "Scan now" next to the game.

Which tab the add-on uses (founder, 2026-12-21): a tab that already shows that game, which it reloads. If
none, a tab that shows another game's page. If none, the Underdog tab that asked first. So once one tab is
on a game page, that same tab is used all night and the other Underdog tabs are left alone.

The scanner learns a game's page from any Underdog page that names the game. If it says Underdog has not
named a game, open Underdog's NBA or NFL page once.

## What it costs

ESPN and the Underdog copy are free. Each look at the books costs 1 Odds API credit for each stat type: 5
credits a look with the five stat types. At the default of a look every 3 minutes (founder, 2026-12-20), a
half-time is about 25 credits a game. A run stops spending at 150 credits.

A look with no fresh Underdog copy of the game (under 60 seconds old) does not read the books and costs
nothing (founder, 2026-12-20). The terminal then says which link broke: the add-on never asked, it is an
older one, Underdog has not named the game, or the page was asked for and no props came back.

## What it compares

- Only the newest page that showed props of a game counts for that game: a prop that is not on it is dropped
  (founder, 2026-12-20). Each game has its own time of copying.
- The same game is the same two teams starting on the same New York date, at ESPN, on Underdog and at the
  books (founder, 2026-12-21): Underdog and the books list a later game of the same two teams days ahead.

## What it saves

Everything goes to `lag_play/data/halftime/`, which is never committed:

- `underdog-*.json`: each Underdog page the add-on copied, numbered so that none is written over.
  `underdog-unread-*.json` are the pages the scanner could not read.
- `pages-*.jsonl`: one line a page: its file, the address it came from, the tab it was in, its type, and
  whether it was read.
- `books-*.json`: each read of the books.
- `looks-*.jsonl`: Underdog's numbers and the books' main numbers side by side, one line a look, also for a
  look that did not read the books.
- `plays-*.jsonl`: the lag plays it listed.

## Not yet proven

- The first real run, 2026-12-20, showed that Underdog offers props at half-time on the game's own page, and
  the add-on copied one such page, opened by a click inside Underdog. At 8:06:32 PM the add-on went silent
  for the rest of the night, and why is not known: its card showed it switched on, with no errors.
- The scan as changed on 2026-12-21 has run against stand-ins of Underdog, ESPN and the books in a test
  browser with this add-on, never against the real signed-in page. Not yet seen on the real site: that
  opening a game's address brings its props, and the address of an NFL game's page (it is taken to have the
  form of an NBA game's).
- A game's page shows part of its props when it opens: 20 on the first screen of a game for which Underdog
  counted 116 markets. The add-on does not scroll or click, so the rest is not copied.
- The lag plays are not graded yet.
