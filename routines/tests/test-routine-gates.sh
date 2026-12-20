#!/bin/bash
# Run: bash routines/tests/test-routine-gates.sh. No network, no tokens.
# gh-push-canary (GitHub push check, cached 10 min, one blocked:github ledger row per routine per hour) and claude-routine's
# gates block (PRECHECK, then the canary), both before any account probe or session (2026-12-16 audit: idle runs, and six
# runs that did their work while GitHub refused every push).
HERE="$(cd "$(dirname "$0")" && pwd)"; BIN="$HERE/../bin"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
mkdir -p "$T/bin"
cat >"$T/probe" <<'EOS'
#!/bin/bash
echo x >>"$FAKE/probe.calls"; cat "$FAKE/word"; exit "$(cat "$FAKE/rc" 2>/dev/null || echo 0)"
EOS
chmod +x "$T/probe"
command -v timeout >/dev/null || { printf '#!/bin/bash\nshift; exec "$@"\n' >"$T/bin/timeout"; chmod +x "$T/bin/timeout"; }   # macOS has none
fresh() { FAKE="$T/$1"; export FAKE; mkdir -p "$FAKE/cache"; echo "${2-ok}" >"$FAKE/word"; }
canary() { PATH="$BIN:$T/bin:$PATH" RUNS_FILE="$FAKE/runs.jsonl" GH_PUSH_PROBE=${PROBE:-$T/probe} GH_PUSH_CACHE_DIR="$FAKE/cache" \
  bash "$BIN/gh-push-canary" "$@" 2>"$FAKE/err"; }
calls() { [ -f "$FAKE/probe.calls" ] && wc -l <"$FAKE/probe.calls" | tr -d ' ' || echo 0; }
rows() { [ -f "$FAKE/runs.jsonl" ] && wc -l <"$FAKE/runs.jsonl" | tr -d ' ' || echo 0; }

# --- gh-push-canary
fresh ok; w=$(canary --routine r --project p); rc=$?
ok "ok: exit 0, prints ok, no ledger row" '[ $rc = 0 ] && [ "$w" = ok ] && [ "$(rows)" = 0 ]'
fresh off email_unverified; w=$(canary --routine r --project p); rc=$?
ok "email_unverified: exit 2, prints the word" '[ $rc = 2 ] && [ "$w" = email_unverified ]'
ok "refusal: one blocked:github row, no tokens, why = the word" \
  '[ "$(rows)" = 1 ] && [ "$(jq -r "[.routine,.project,.result,.why,(.tokens_in|tostring)]|join(\" \")" "$FAKE/runs.jsonl")" = "r p blocked:github email_unverified null" ]'
canary --routine r --project p >/dev/null; canary --routine r --project p >/dev/null
ok "within 10 min: probe asked once, one row per routine per hour" '[ "$(calls)" = 1 ] && [ "$(rows)" = 1 ]'
canary --routine other --project p >/dev/null
ok "another routine gets its own row" '[ "$(rows)" = 2 ] && [ "$(calls)" = 1 ]'
touch -t 202001010000 "$FAKE/cache/gh-push-probe-$(id -un)"; echo ok >"$FAKE/word"; w=$(canary); rc=$?
ok "cache older than 10 min: asks again" '[ $rc = 0 ] && [ "$w" = ok ] && [ "$(calls)" = 2 ]'
fresh liar; echo 2 >"$FAKE/rc"; w=$(canary); rc=$?
ok "prints ok but exits 2: error, no run" '[ $rc = 2 ] && [ "$w" = error ]'
fresh silent ""; w=$(canary); rc=$?
ok "no answer: error, no run" '[ $rc = 2 ] && [ "$w" = error ]'
fresh none; w=$(PROBE="$T/no-such-probe" canary --routine r --project p); rc=$?
ok "gh-push-probe not installed: exit 0 (runs start as before), no row" '[ $rc = 0 ] && [ "$w" = no-probe ] && [ "$(rows)" = 0 ]'

# --- claude-routine gates block, with stubs
sed -n '/^# >>> gates/,/^# <<< gates/p' "$BIN/claude-routine" >"$T/gates.sh"
[ -s "$T/gates.sh" ] || { echo "FAIL gates block not found in claude-routine"; exit 1; }
cat >"$T/bin/gh-push-canary" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/canary.calls"; cat "$FAKE/word"; [ "$(cat "$FAKE/word")" = ok ] || exit 2
EOS
chmod +x "$T/bin/gh-push-canary"
gates() { # gates [conf lines…]: runs the block like claude-routine does; $FAKE/out, $FAKE/ledger, $GRC
  ( set -euo pipefail; name=r repo=p dir="$FAKE"; PRECHECK= PUSH_CHECK=; for l in "$@"; do eval "$l"; done
    ledger_add() { echo "$1|${2:-}" >>"$FAKE/ledger"; }
    PATH="$T/bin:$PATH"; . "$T/gates.sh"; echo REACHED ) >"$FAKE/out" 2>&1; GRC=$?; }
fresh g1; gates
ok "no PRECHECK, GitHub ok: the run goes on" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/ledger" ]'
fresh g2; gates 'PRECHECK="exit 1"'
ok "PRECHECK exit 1: stops, exit 0, ledgered idle, canary not asked" \
  '[ $GRC = 0 ] && ! grep -q REACHED "$FAKE/out" && grep -q "^idle|precheck: no work" "$FAKE/ledger" && [ ! -e "$FAKE/canary.calls" ] && grep -q "r skipped, PRECHECK found no work" "$FAKE/out"'
fresh g3; gates 'PRECHECK="test -f \"$FAKE/word\""'
ok "PRECHECK exit 0: the run goes on (runs in the clone dir)" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out"'
fresh g4; gates 'PRECHECK="exit 3"'
ok "PRECHECK other exit: the run goes on, says so" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && grep -q "PRECHECK exited 3" "$FAKE/out"'
fresh g5 email_unverified; gates
ok "GitHub refuses: stops, exit 0, no idle row (the canary writes blocked:github)" \
  '[ $GRC = 0 ] && ! grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/ledger" ] && grep -q "skipped, GitHub refuses pushes (email_unverified)" "$FAKE/out" && grep -q -- "--routine r --project p" "$FAKE/canary.calls"'
ok "skip lines never say \"not started\" (failure-classes would file them)" '! grep -q "not started" "$FAKE/out"'
fresh g6 email_unverified; gates 'PUSH_CHECK=0'
ok "PUSH_CHECK=0: no GitHub check" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/canary.calls" ]'
fresh g7; mv "$T/bin/gh-push-canary" "$T/canary.off"; gates
ok "canary not installed: the run goes on" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out"'
mv "$T/canary.off" "$T/bin/gh-push-canary"
# the gates sit before the account probe and the previous-run removal, and the conf cannot inherit them from the caller
ok "gates run before ledger close and the account loop" \
  '[ "$(grep -n "^gate_github || exit 0" "$BIN/claude-routine" | cut -d: -f1)" -lt "$(grep -n "^ledger close --routine" "$BIN/claude-routine" | cut -d: -f1)" ]'
ok "PRECHECK and PUSH_CHECK reset before the conf is read" 'grep -q "^MODE= BASE= GOAL= PRECHECK= PUSH_CHECK=$" "$BIN/claude-routine"'

# --- merge-path gate in claude-routine
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/tracker.calls"; printf '{"next":{"kind":"%s"}}\n' "${FAKE_KIND:-NEW}"
EOS
cat >"$T/bin/merge-path-check" <<'EOS'
#!/bin/bash
echo "CI_HOURS=${CI_HOURS:-} $*" >>"$FAKE/mp.calls"; echo "${FAKE_MP_MSG:-5 open PRs wait to merge}"; exit "${FAKE_MP_RC:-2}"
EOS
chmod +x "$T/bin/tracker" "$T/bin/merge-path-check"
mgates() {
  ( set -euo pipefail; name=r repo=p dir="$FAKE"; PRECHECK= PUSH_CHECK= MERGE_CHECK= CI_HOURS= TRACKER_REPO= CODE_REPO=
    for l in "$@"; do eval "$l"; done
    ledger_add() { echo "$1|${2:-}" >>"$FAKE/ledger"; }
    PATH="$T/bin:$PATH"; . "$T/gates.sh"; echo REACHED ) >"$FAKE/out" 2>&1; GRC=$?; }
fresh m1; mgates 'TRACKER_REPO=o/t' 'CODE_REPO=o/code' 'CI_HOURS="Mon-Fri 09:00-18:00 Asia/Kolkata"'
ok "merge-path blocks NEW on timer start (passes CI_HOURS, no \"not started\")" \
  '[ $GRC = 0 ] && ! grep -q REACHED "$FAKE/out" && grep -q "skipped, merge path blocked (5 open PRs wait to merge)" "$FAKE/out" && ! grep -q "not started" "$FAKE/out" && grep -q "CI_HOURS=Mon-Fri 09:00-18:00 Asia/Kolkata --routine r --repo o/code" "$FAKE/mp.calls"'
fresh m2; FAKE_KIND=LEFTOVER mgates 'TRACKER_REPO=o/t' 'CODE_REPO=o/code'
ok "merge-path skips LEFTOVER" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/mp.calls" ]'
fresh m3; mgates 'TRACKER_REPO=o/t' 'CODE_REPO=o/code' 'MERGE_CHECK=0'
ok "MERGE_CHECK=0 skips merge-path" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/mp.calls" ]'
fresh m4; DISPATCH_PROFILE=alt mgates 'TRACKER_REPO=o/t' 'CODE_REPO=o/code'
ok "DISPATCH_PROFILE set: claude-routine does not ask merge-path twice" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/mp.calls" ]'
fresh m5; mgates
ok "no TRACKER_REPO: merge-path not asked" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out" && [ ! -e "$FAKE/mp.calls" ]'
fresh m6; mv "$T/bin/merge-path-check" "$T/mp.off"; mgates 'TRACKER_REPO=o/t' 'CODE_REPO=o/code'
ok "merge-path-check not installed: the run goes on" '[ $GRC = 0 ] && grep -q REACHED "$FAKE/out"'
mv "$T/mp.off" "$T/bin/merge-path-check"
ok "MERGE_CHECK and CI_HOURS reset before the conf is read" 'grep -q "^MERGE_CHECK= CI_HOURS=" "$BIN/claude-routine"'

# --- runner guard in claude-routine (T-225)
runner_line=$(grep -m1 'runner is build-task' "$BIN/claude-routine" || true)
ok "claude-routine has build-task runner guard" '[ -n "$runner_line" ]'
if [ -n "$runner_line" ]; then
  fresh r1; mkdir -p "$FAKE/conf" "$FAKE/sw"
  printf 'PROFILE=main\nREPO=p\nRUNNER=build-task\n' >"$FAKE/conf/demo.conf"
  ( set -euo pipefail; ROUTINE_SWITCH="$BIN/routine-switch" SWITCH_CONF_DIR="$FAKE/conf" SWITCH_FILE="$FAKE/sw/switch.json" \
    bash -c "$runner_line; echo REACHED" _ demo ) >"$FAKE/out" 2>&1; RRC=$?
  ok "runner=build-task: exits 0, one skip line, never says not started" \
    '[ $RRC = 0 ] && ! grep -q REACHED "$FAKE/out" && grep -q "demo skipped, runner is build-task" "$FAKE/out" && ! grep -q "not started" "$FAKE/out"'
  printf 'PROFILE=main\nREPO=p\n' >"$FAKE/conf/demo.conf"
  ( set -euo pipefail; ROUTINE_SWITCH="$BIN/routine-switch" SWITCH_CONF_DIR="$FAKE/conf" SWITCH_FILE="$FAKE/sw/switch.json" \
    bash -c "$runner_line; echo REACHED" _ demo ) >"$FAKE/out" 2>&1; RRC=$?
  ok "runner=claude: continues as before" '[ $RRC = 0 ] && grep -q REACHED "$FAKE/out"'
fi
exit $fail
