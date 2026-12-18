#!/bin/bash
# UserPromptSubmit and SubagentStart hook for the cloud copy: hands every message and every subagent the founder
# rules and the betting rules. On the Mac the same rules come from ~/.claude/hooks, so this stays quiet there.
[ "${SLIP_SCANNER_CLOUD:-}" = 1 ] || exit 0
rules="$(cat "$CLAUDE_PROJECT_DIR/.claude/rules/founder.txt"; echo; cat "$CLAUDE_PROJECT_DIR/.claude/rules/betting.txt")"
if [ "${1:-}" = subagent ]; then
  python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"SubagentStart","additionalContext":sys.argv[1]}}))' "$rules"
else
  printf '%s\n' "$rules"
fi
