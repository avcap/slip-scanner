#!/bin/bash
# Grades every finished game from ESPN's box scores, then shows your placed slips and the money. Free.
set -euo pipefail
cd "$(dirname "$0")"
./picks.sh --command=grade
echo
./picks.sh --command=my-slips
