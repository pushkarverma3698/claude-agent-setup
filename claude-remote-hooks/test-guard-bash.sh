#!/bin/bash
# Usage: ./claude-remote-hooks/test-guard-bash.sh   (needs jq)
HOOK="$(cd "$(dirname "$0")" && pwd)/guard-bash.sh"; fails=0
check() { # check <want exit> <command>
  local got; got=$(jq -n --arg c "$2" '{tool_name: "Bash", tool_input: {command: $c}}' | "$HOOK" 2>/dev/null; echo $?)
  if [ "$got" = "$1" ]; then echo "ok   $1 $2"; else echo "FAIL want $1 got $got: $2"; fails=$((fails + 1)); fi
}
# `scratch` cases are this guard's own: agy-guard replays only the `check` lines and has its own rm rules.
scratch() { check "$@"; }
check 2 'git push origin main'
check 2 'git push -u origin HEAD:main'
check 2 'git push origin +master'
check 2 'git -C /repo push origin main'
check 2 'cd /x && git push origin main && echo done'
export CLAUDE_JOB_DIR=/home/u/.claude/jobs/j1
scratch 0 'rm -rf /tmp/x'
check 2 'rm -rf ~/x'
check 2 'rm -rf $HOME/x'
check 2 'rm -r -f /'
scratch 0 'rm -rf /tmp/x-$$'
scratch 0 'T=/tmp/x-$$; mkdir $T; rm -rf $T'
scratch 0 'D=/tmp/build-1 && rm -rf "$D"'
check 2 'T=$(mktemp -d); rm -rf $T'
check 2 'T=$HOME/x; rm -rf $T'
check 2 'T=/tmp; rm -rf $T'
scratch 0 'rm -rf $CLAUDE_JOB_DIR/tmp/work1'
check 2 'rm -rf $CLAUDE_JOB_DIR/tmp'
check 2 'rm -rf $CLAUDE_JOB_DIR/other'
check 0 "grep -n 'rm -rf ~/x' notes.txt"
check 0 'git commit -m "rm -rf ~/x is refused"'
check 0 $'cat <<EOF\nrm -rf ~/x\nEOF'
check 0 'ssh host "echo rm -rf /srv"'
check 0 'git push -u origin feat/x && gh pr create --base main --title t'
check 0 'git push -q -u origin chore/x 2>&1 | tail -1; gh pr create --base main'
check 0 'git push origin feat/main-fix'
check 0 'git push origin main-fix'
check 0 'git push; echo main'
check 0 'gh pr merge 12 --merge && git checkout main'
[ "$fails" = 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
