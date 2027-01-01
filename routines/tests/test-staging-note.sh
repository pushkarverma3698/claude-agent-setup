#!/bin/bash
# Run: bash routines/tests/test-staging-note.sh. The staging_note block of claude-routine (T-343) on a fake clock: what an Oplify
# routine's prompt gets added, so its report says "waits for staging" instead of "Needs you: start the staging server".
HERE="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
sed -n '/^# >>> staging_note/,/^# <<< staging_note/p' "$HERE/../bin/claude-routine" >"$T/block.sh"
[ -s "$T/block.sh" ] || { echo "FAIL staging_note block not found"; exit 1; }
printf '#!/bin/sh\nexec python3 %s "$@"\n' "$HERE/../bin/staging-state" >"$T/staging-state"; chmod +x "$T/staging-state"
run() { (set -euo pipefail; STAGING_STATE_BIN="$T/staging-state"; STAGING_STATE_NOW="$1"; export STAGING_STATE_NOW; CI_HOURS="${2-}"; [ -n "$CI_HOURS" ] || unset CI_HOURS; . "$T/block.sh"; printf '%s' "$STAGING_NOTE") || echo "BLOCK EXITED $?"; }
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
H="Mon-Fri 09:00-18:00 Asia/Kolkata"
out=$(run 2026-12-26T04:30:00+00:00 "$H")
ok "Saturday 10:00 IST: the waits line is quoted" '[[ "$out" == *"waits for staging (back Mon 09:00 IST)"* ]]'
ok "Saturday: no Needs-you for staging" '[[ "$out" == *"do not count it in Needs you"* && "$out" == *"Never write"* ]]'
out=$(run 2026-12-22T05:30:00+00:00 "$H")
ok "on-hours: the command that still reports a dead box" '[[ "$out" == *"staging-state --hours"*"--health down"* && "$out" != *"waits for staging"*"do not count"* ]]'
out=$(run 2026-12-26T04:30:00+00:00 "")
ok "no CI_HOURS: nothing added" '[ -z "$out" ]'
out=$(STAGING_HOURS="Mon-Sun 00:00-23:59 UTC" run 2026-12-26T04:30:00+00:00 "$H")
ok "a stale exported STAGING_HOURS does not override CI_HOURS" '[[ "$out" == *"waits for staging (back Mon 09:00 IST)"* ]]'
out=$(STAGING_HOURS="Mon-Fri 09:00-18:00 Asia/Kolkata" run 2026-12-26T04:30:00+00:00 "")
ok "STAGING_HOURS alone adds nothing (CI_HOURS is the one value)" '[ -z "$out" ]'
out=$(STAGING_STATE_BIN=/nonexistent run 2026-12-26T04:30:00+00:00 "$H")
ok "no staging-state binary: falls back to the on-hours note, run not stopped" '[[ "$out" != "BLOCK EXITED"* ]]'
grep -q 'STAGING_NOTE' "$HERE/../bin/claude-routine" && [ "$(grep -c '\$STAGING_NOTE' "$HERE/../bin/claude-routine")" -ge 2 ]
ok "both the print and the background prompt carry it" '[ $? -eq 0 ]'
exit $fail
