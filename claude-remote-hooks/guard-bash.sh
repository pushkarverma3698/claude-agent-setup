#!/bin/bash
# PreToolUse(Bash): block recursive force-delete and direct pushes to main/master.
# Exit 2 = deny; stderr is shown to Claude. Pushes to branches merely containing "main" pass.
IN=$(cat); CMD=$(jq -r '.tool_input.command // ""' <<<"$IN")
# rm -rf is judged by the same parser as the VPS token-guard (token_guard/rm.py): it reads shell words, so quoted or
# heredoc text never trips it, and scratch (/tmp/<name>, $CLAUDE_JOB_DIR/tmp/<name>, a var set to one) passes (T-129).
HERE=$(cd "$(dirname "$0")" && pwd)
if [[ "$CMD" == *rm* ]]; then
  CWD=$(jq -r '.cwd // ""' <<<"$IN"); [ -n "$CWD" ] || CWD=$PWD
  RM_CMD=$CMD RM_CWD=$CWD python3 -c 'import os, sys; sys.path.insert(0, sys.argv[1])
from token_guard.rm import check_rm
check_rm(os.environ["RM_CMD"], os.environ["RM_CWD"])' "$HERE" 2>&1 >/dev/null | sed 's/^BLOCKED by token-guard/BLOCKED/' >&2
  [ "${PIPESTATUS[0]}" = 2 ] && exit 2
fi
# Each command of a chain is judged on its own (2026-11-07: `git push -u origin feat/x && gh pr create --base main`
# was refused 47 times in 7 days, because the old pattern ran from `git push` to the end of the line).
segs=${CMD//&&/$'\n'}; segs=${segs//||/$'\n'}; segs=${segs//;/$'\n'}; segs=${segs//|/$'\n'}
while IFS= read -r seg; do
  if echo "$seg" | grep -qE '(^|[[:space:]])git([[:space:]]+-C[[:space:]]+[^[:space:]]+)?[[:space:]]+push\b.*([[:space:]]|:|\+)(main|master)([[:space:]]|$)'; then
    echo 'BLOCKED: direct push to main. Push a feature branch and open a PR.' >&2; exit 2
  fi
done <<<"$segs"
exit 0
