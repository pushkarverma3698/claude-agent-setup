#!/bin/bash
# Run: bash routines/tests/test-budgets.sh. Runs the budgets block of claude-routine on fixture files.
HERE="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
sed -n '/^# >>> budgets/,/^# <<< budgets/p' "$HERE/../bin/claude-routine" >"$T/block.sh"
[ -s "$T/block.sh" ] || { echo "FAIL budgets block not found"; exit 1; }
# claude-routine runs under `set -euo pipefail`; so does the block here (2026-12-09: with no budgets.md the grep
# pipeline exited 1 and every routine died before starting)
run() { (set -euo pipefail; D="$T"; BUDGETS_FILE="$1"; task="base"; . "$T/block.sh"; printf '%s' "$task") || echo "BLOCK EXITED $?"; }
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
out=$(run "$T/none.md")
ok "no file: paid calls stay a money question" '[[ "$out" == *"none set"*"money question"* ]]'
printf '| service | monthly cap | owner card |\n|---|---|---|\n| apify | USD 30 | founderos-jobs T-1 |\n| gemini | USD 10 | T-2 |\n' >"$T/b.md"
out=$(run "$T/b.md")
ok "rows reach the prompt" '[[ "$out" == *"| apify | USD 30 | founderos-jobs T-1 |"* && "$out" == *"| gemini | USD 10 | T-2 |"* ]]'
ok "header and separator not duplicated" '[ "$(grep -c "service" <<<"$out")" = 1 ] && ! grep -q "^|---" <<<"$out"'
ok "stop rule stated" '[[ "$out" == *"at or over a cap, stop"* ]]'
printf '| service | monthly cap | owner card |\n|---|---|---|\n' >"$T/empty.md"
out=$(run "$T/empty.md")
ok "header only: none set" '[[ "$out" == *"none set"* ]]'
exit $fail
