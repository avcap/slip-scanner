#!/bin/bash
# SessionStart hook for the cloud copy: installs Python 3.12 and the scanner, so ./scripts/bet.sh works. Quiet on
# the Mac, which has its own setup in scripts/picks.sh. Takes about a minute the first time in a session.
[ "${SLIP_SCANNER_CLOUD:-}" = 1 ] || exit 0
set -uo pipefail
cd "$CLAUDE_PROJECT_DIR" || exit 0
if [ -e .venv/ready ] && [ ! pyproject.toml -nt .venv/ready ]; then
  echo "slip-scanner is set up."
  exit 0
fi
python="$(command -v python3.12 || true)"
if [ -z "$python" ]; then
  command -v uv >/dev/null || python3 -m pip install --quiet --user uv >/dev/null 2>&1
  uv="$(command -v uv || echo "$HOME/.local/bin/uv")"
  "$uv" python install 3.12 >/dev/null 2>&1 && python="$("$uv" python find 3.12)"
fi
if [ -z "$python" ]; then
  echo "slip-scanner setup: could not find or install Python 3.12."
  exit 0
fi
if "$python" -m venv .venv && .venv/bin/pip install --quiet --editable '.[dev]'; then
  touch .venv/ready
  echo "slip-scanner is set up with $("$python" --version)."
else
  echo "slip-scanner setup: installing the packages failed."
fi
