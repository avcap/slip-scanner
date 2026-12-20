# slip-scanner

Finds pick'em slips worth more than they cost, by the fair prices of six books read from The Odds API, and keeps
a graded log of every book and strategy. The founder places
every slip by hand. Betting days: follow RUNBOOK.md. The founder rules and the betting rules come from hooks
(`.claude/rules/`), on the Mac and in the cloud.

- The founder is not technical about odds: plain words, answer first.
- Never print DATABASE_URL or ODDS_API_KEY. In the cloud the database is the live Neon one: never upgrade its
  tables or delete from it without the founder's yes. `bet.sh` spends Odds API credits at every run (about 10
  per game, founder's yes 2026-12-20); any other spending of credits needs the founder's yes.
- Checks before saying anything is done: `ruff format --line-length 110`, `ruff check --line-length 110 --select
  E,F,I,B,UP,SIM src tests migrations`, `mypy --strict src` (with types-PyYAML), and `pytest` with
  TEST_DATABASE_URL set to a database whose name ends in `_test`.
- No commits to main, pushes or merges without the founder asking.
