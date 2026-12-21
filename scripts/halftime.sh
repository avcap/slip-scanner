#!/bin/bash
# The half-time lag scan (founder, 2026-12-20: a test of catching a lag during the break).
# Runs on the computer whose Chrome has Underdog open and signed in, with the add-on of
# lag_play/halftime/extension loaded. It watches ESPN for half-time (free), then reads the books:
# 1 Odds API credit for each stat type, each look, each game. It stops spending at 150 credits a run.
#   ./scripts/halftime.sh                 looks at the books every 5 minutes while a game is at half-time
#   ./scripts/halftime.sh --every 180     ... every 3 minutes
#   ./scripts/halftime.sh --max-credits 60
# Stop it with Ctrl-C. Everything it sees is saved in lag_play/data/halftime/.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python -u lag_play/halftime/halftime.py "$@"
