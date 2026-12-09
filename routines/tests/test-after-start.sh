#!/bin/bash
# Run: bash routines/tests/test-after-start.sh. Runs claude-routine's after_start block under its real shell options
# with only the variables set before it, so a variable the block reads but nothing sets fails here, not on every run
# (2026-12-09: T-97 dropped $ref, the closing echo hit "ref: unbound variable" and every started run exited 1).
HERE="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
sed -n '/^# >>> after_start/,/^# <<< after_start/p' "$HERE/../bin/claude-routine" >"$T/block.sh"
[ -s "$T/block.sh" ] || { echo "FAIL after_start block not found"; exit 1; }
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
run() { (set -euo pipefail
  ledger_start() { :; }; logger() { :; }; label_of() { echo "$1"; }
  name=r label="routine: r x" profile=main repo=o wt=/w/r out="backgrounded · 1 · routine: r x"
  [ -z "${1:-}" ] || BASE=$1
  . "$T/block.sh"); }
out=$(run 2>&1); rc=$?
ok "default branch: exits 0" '[ $rc = 0 ]'
ok "default branch: says where it started" '[[ "$out" == *"started routine: r x (main, o, worktree /w/r from origin/HEAD)"* ]]'
out=$(run beta 2>&1); rc=$?
ok "BASE set: exits 0 and names it" '[ $rc = 0 ] && [[ "$out" == *"from beta)"* ]]'
exit $fail
