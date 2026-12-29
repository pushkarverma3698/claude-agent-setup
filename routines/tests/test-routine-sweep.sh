#!/bin/bash
# Runs routines/bin/routine-sweep against fake tracker, claude-routine, claude-notify and claude on PATH. No network, no tokens.
# Usage: bash routines/tests/test-routine-sweep.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SWEEP="$HERE/../bin/routine-sweep"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"; export TASK_DOC="$HERE/../bin/task-doc" PYTHONDONTWRITEBYTECODE=1

# tracker: prints $FAKE/next.json (exit $FAKE/tracker_rc); refuses a card without the brief labels by task-doc's own list (T-375). claude-routine and claude-notify only log what they got.
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/tracker.log"
[ "$1" != add ] || python3 - "$TASK_DOC" "$@" <<'PY' || exit 2
import sys
from importlib.machinery import SourceFileLoader
td = SourceFileLoader("td", sys.argv[1]).load_module(); a = sys.argv[2:]
gone = td.missing_lead_labels(a[a.index("--notes") + 1])
if gone: sys.exit("tracker: missing: " + ", ".join(gone))
PY
[ "$1" = list ] && [ -f "$FAKE/list.json" ] && { cat "$FAKE/list.json"; exit 0; }; cat "$FAKE/next.json"; exit "$(cat "$FAKE/tracker_rc" 2>/dev/null || echo 0)"
EOS
cat >"$T/bin/claude-routine" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/started"; [ ! -f "$FAKE/routine_out" ] || cat "$FAKE/routine_out"
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
if [ "${1:-}" = --flush ]; then echo flush >>"$FAKE/flush"; exit 0; fi
k=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }
echo "$k" >>"$FAKE/kinds"
if [ $# -gt 0 ]; then printf '%s\n----\n' "$1" >>"$FAKE/notify"; else cat >>"$FAKE/notify"; echo ----  >>"$FAKE/notify"; fi
echo "${FAKE_NOTIFY_ANS:-sent}"
EOS
cat >"$T/bin/runs" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/runs.log"; exit "$(cat "$FAKE/runs_rc" 2>/dev/null || echo 0)"
EOS
cat >"$T/bin/fake-switch" <<'EOS'
#!/bin/bash
# is-off NAME: exit 0 + reason while held off, 1 when it may run (like routine-switch); $FAKE/switch holds "off", "paused" or "on"
[ "$1" = is-off ] || exit 9
case "$(cat "$FAKE/switch")" in off) echo "all routines switched off by x at 2026-12-19T00:00:00Z"; exit 0;; paused) echo "paused by x"; exit 0;; *) exit 1;; esac
EOS
command -v timeout >/dev/null || printf '#!/bin/bash\nshift; exec "$@"\n' >"$T/bin/timeout"   # macOS has none
printf '#!/bin/bash\ncat >>"${FC_IN:-/dev/null}"\n' >"$T/bin/failure-classes"; printf '#!/bin/bash\nexit 0\n' >"$T/bin/journalctl"
cat >"$T/claude" <<'EOS'
#!/bin/bash
[ "$1 $2 $3" = "agents --json --all" ] && cat "$FAKE/agents.json"
EOS
cat >"$T/profile-env" <<'EOS'
claude="$FAKE/claude"; export CLAUDE_CONFIG_DIR="$FAKE/cfg"
EOS
chmod +x "$T/bin/"* "$T/claude"
ln -s "$HERE/../bin/routine-dispatch" "$T/bin/routine-dispatch"   # the real cooling check, against $FAKE/runs.jsonl

# fresh <name> [conf body]: new fake world; sets FAKE
fresh() {
  FAKE="$T/$1"; export FAKE RUNS_FILE="$T/$1/runs.jsonl"; mkdir -p "$FAKE/conf" "$FAKE/cfg/jobs" "$FAKE/home"
  cp "$T/claude" "$FAKE/claude"; echo '[]' >"$FAKE/agents.json"
  echo '{"next":{"kind":"NONE"},"leftover":[],"held":[],"blocked":[],"new":[],"notready":[]}' >"$FAKE/next.json"
  printf '%s\n' "${2-TRACKER_REPO=acme/tasks
PROFILE=main}" >"$FAKE/conf/proj.conf"
}
sweep() { # sweep [args]: stdout+stderr in $FAKE/out, exit code in $RC
  PATH="$T/bin:$PATH" SWEEP_NO_SUDO=1 SWEEP_CONF_DIR="$FAKE/conf" SWEEP_STATE_DIR="$FAKE/state" SWEEP_PROFILE_ENV="$T/profile-env" \
    SWEEP_HOME="$FAKE/home" SWEEP_CI_REPOS="${CI_REPOS:-}" NOTIFY_TZ=UTC bash "$SWEEP" "$@" >"$FAKE/out" 2>&1; RC=$?
}
lines() { if [ -f "$FAKE/$1" ]; then grep -c "$2" "$FAKE/$1" || true; else echo 0; fi; }
now_ms() { echo $(( $(date +%s) * 1000 - ${1:-3600} * 1000 )); }
LEFT='{"next":{"kind":"LEFTOVER","task":"T-207"},"leftover":[{"task":"T-207","title":"Fulfil","status":"Building","run":"e1dfd548","environment":"vps"}],"held":[],"blocked":[],"new":[],"notready":[]}'
blocked_json() { # blocked_json <updated ISO>
  echo '{"next":{"kind":"NONE"},"leftover":[],"held":[],"new":[],"notready":[],"blocked":[{"task":"T-9","title":"Pay vendor","status":"Blocked","environment":"vps","run":"abc123","branch":"feat/t9-pay","pr":"12","blocker":"needs founder: approve the invoice","updated":"'"$1"'"}]}'; }
dead_agent() { echo '[{"id":"e1dfd548","kind":"background","name":"routine: proj 2026-10-31 03:04 UTC","state":"failed","startedAt":'"$(now_ms)"'}]'; }

# 1. leftovers -> claude-routine <name>
fresh a; echo "$LEFT" >"$FAKE/next.json"; sweep
[ "$RC" = 0 ] && [ "$(lines started '^proj$')" = 1 ] && ok "leftovers start the routine" || bad "leftovers: rc=$RC started=$(cat "$FAKE/started" 2>/dev/null) out=$(cat "$FAKE/out")"
grep -q -- '--conf' "$FAKE/tracker.log" && ok "tracker is asked with --conf" || bad "tracker args: $(cat "$FAKE/tracker.log")"

# 1b. a live lead: claude-routine itself skips (slot_busy) and says why; the sweep passes that reason on and does not fail
fresh a2; echo "$LEFT" >"$FAKE/next.json"; echo 'claude-routine: slot skipped, proj run e1dfd548 (main) is still working (last record 3 min ago); it is left alone' >"$FAKE/routine_out"; sweep
[ "$RC" = 0 ] && grep -q 'slot skipped, proj run e1dfd548' "$FAKE/out" && ok "live lead: skip reason printed, exit 0" || bad "live lead: rc=$RC out=$(cat "$FAKE/out")"

# 1c. run ledger: closed once per sweep, never on --dry-run, and a failing close does not stop the starts
fresh a3; echo "$LEFT" >"$FAKE/next.json"; sweep
[ "$(lines runs.log '^close$')" = 1 ] && ok "sweep closes the run ledger once" || bad "ledger close: $(cat "$FAKE/runs.log" 2>/dev/null) out=$(cat "$FAKE/out")"
fresh a4; sweep --dry-run
[ ! -e "$FAKE/runs.log" ] && ok "--dry-run leaves the ledger alone" || bad "dry-run ledger: $(cat "$FAKE/runs.log")"
fresh a5; echo "$LEFT" >"$FAKE/next.json"; echo 1 >"$FAKE/runs_rc"; sweep
[ "$RC" != 0 ] && [ "$(lines started '^proj$')" = 1 ] && ok "failed ledger close: still starts, exit non-zero" || bad "ledger rc: rc=$RC out=$(cat "$FAKE/out")"

# 1d. cooling (2026-12-16 audit: the sweep restarted T-142 six times): the leftover's last run ended blocked on the task
# an hour ago and the card has not changed since -> no start, says why; 13 h ago -> starts
cool_row() { printf '{"run":"r1","routine":"proj","tasks":["T-207"],"start":"%s","end":"%s","result":"blocked:needs-you","why":"needs the Vercel seat"}\n' \
  "$(date -u -d "-$1 min" +%FT%TZ)" "$(date -u -d "-$1 min" +%FT%TZ)" >"$FAKE/runs.jsonl"; }
fresh a6; echo "$LEFT" >"$FAKE/next.json"; cool_row 60; sweep
[ "$RC" = 0 ] && [ ! -e "$FAKE/started" ] && grep -q 'skip proj: T-207 waits until .*its last run ended blocked:needs-you (needs the Vercel seat)' "$FAKE/out" \
  && ok "leftover blocked an hour ago: not restarted, says why" || bad "cooling: rc=$RC out=$(cat "$FAKE/out")"
fresh a7; echo "$LEFT" >"$FAKE/next.json"; cool_row 780; sweep
[ "$RC" = 0 ] && [ "$(lines started '^proj$')" = 1 ] && ok "blocked 13 h ago: restarted" || bad "cooled too long: rc=$RC out=$(cat "$FAKE/out")"

# 1e. the runtime switch (T-190): a routine held off by routine-switch keeps its leftovers waiting; switched on again, it starts
fresh a8; echo "$LEFT" >"$FAKE/next.json"; mkdir -p "$FAKE/sw"
printf '{"paused":{"proj":{"by":"telegram:1","at":"2026-12-17T00:00:00Z"}}}' >"$FAKE/sw/switch.json"
ROUTINE_SWITCH="$HERE/../bin/routine-switch" SWITCH_FILE="$FAKE/sw/switch.json" SWITCH_CONF_DIR="$FAKE/conf" sweep
[ "$RC" = 0 ] && [ ! -e "$FAKE/started" ] && grep -q 'skip proj: switched off (paused by telegram:1' "$FAKE/out" \
  && ok "switched off: leftovers wait, says why" || bad "switch: rc=$RC out=$(cat "$FAKE/out")"
echo '{}' >"$FAKE/sw/switch.json"
ROUTINE_SWITCH="$HERE/../bin/routine-switch" SWITCH_FILE="$FAKE/sw/switch.json" SWITCH_CONF_DIR="$FAKE/conf" sweep
[ "$RC" = 0 ] && [ "$(lines started '^proj$')" = 1 ] && ok "switched on: leftovers start" || bad "switch on: rc=$RC out=$(cat "$FAKE/out")"

# 1f. runner=build-task (T-225): sweep skips the lane with exit 0 and one line
fresh a9; echo "$LEFT" >"$FAKE/next.json"; mkdir -p "$FAKE/sw"
printf '{"runners":{"proj":"build-task"}}' >"$FAKE/sw/switch.json"
ROUTINE_SWITCH="$HERE/../bin/routine-switch" SWITCH_FILE="$FAKE/sw/switch.json" SWITCH_CONF_DIR="$FAKE/conf" sweep
[ "$RC" = 0 ] && [ ! -e "$FAKE/started" ] && [ ! -e "$FAKE/tracker.log" ] && grep -q 'skip proj: runner is build-task' "$FAKE/out" \
  && ok "runner=build-task: skipped with exit 0, tracker untouched" || bad "runner guard: rc=$RC out=$(cat "$FAKE/out")"

# 2. nothing left over (new work is the routine's own schedule) -> no start
fresh b; sweep
[ "$RC" = 0 ] && [ ! -e "$FAKE/started" ] && grep -q 'skip proj: no leftovers' "$FAKE/out" && ok "no leftovers, no start, says why" || bad "none: rc=$RC out=$(cat "$FAKE/out")"

# 3. PAUSED=1 and no TRACKER_REPO -> skipped before tracker is even called
fresh c "TRACKER_REPO=acme/tasks
PROFILE=main
PAUSED=1"; echo "$LEFT" >"$FAKE/next.json"; sweep
[ ! -e "$FAKE/started" ] && [ ! -e "$FAKE/tracker.log" ] && grep -q 'paused' "$FAKE/out" && ok "PAUSED=1 is skipped" || bad "paused: $(cat "$FAKE/out")"
fresh d "PROFILE=main"; echo "$LEFT" >"$FAKE/next.json"; sweep
[ ! -e "$FAKE/started" ] && [ ! -e "$FAKE/tracker.log" ] && grep -q 'no TRACKER_REPO' "$FAKE/out" && ok "no TRACKER_REPO is skipped" || bad "no repo: $(cat "$FAKE/out")"

# 4. tracker failure: no start, no notify, non-zero exit so the unit shows failed
fresh e; echo "$LEFT" >"$FAKE/next.json"; echo 2 >"$FAKE/tracker_rc"; sweep
[ "$RC" != 0 ] && [ ! -e "$FAKE/started" ] && ok "tracker error: no start, exit non-zero" || bad "tracker rc: rc=$RC"

# 5. dead run: one notify naming the run and the task back in the queue; the second sweep says nothing
fresh f; echo "$LEFT" >"$FAKE/next.json"; dead_agent >"$FAKE/agents.json"; mkdir -p "$FAKE/cfg/jobs/e1dfd548"; echo '{}' >"$FAKE/cfg/jobs/e1dfd548/state.json"
FAKE_NOTIFY_ANS=logged sweep; FAKE_NOTIFY_ANS=logged sweep
n=$(lines notify '^proj e1dfd548 died ')
[ "$RC" = 0 ] && [ "$n" = 1 ] && grep -q 'T-207 back in queue' "$FAKE/notify" && [ "$(cat "$FAKE/kinds" 2>/dev/null)" = log ] \
  && ok "dead run: one notify (--kind log, logged accepted), second sweep silent" || bad "dead: rc=$RC n=$n kinds=$(cat "$FAKE/kinds" 2>/dev/null) notify=$(cat "$FAKE/notify" 2>/dev/null)"
[ "$(lines flush '^flush$')" = 2 ] && ok "sweep calls claude-notify --flush once per sweep" || bad "flush count: $(lines flush '^flush$')"
# a run that is still working, or done, or died days ago, is not reported
fresh g; echo "$LEFT" >"$FAKE/next.json"
echo '[{"id":"11111111","kind":"background","name":"routine: proj x","state":"working","startedAt":'"$(now_ms)"'},{"id":"22222222","kind":"background","name":"routine: proj y","state":"done","startedAt":'"$(now_ms)"'},{"id":"33333333","kind":"background","name":"routine: proj z","state":"failed","startedAt":'"$(now_ms 259200)"'},{"id":"44444444","kind":"background","name":"routine: other x","state":"failed","startedAt":'"$(now_ms)"'}]' >"$FAKE/agents.json"
sweep
[ ! -e "$FAKE/notify" ] && ok "working, done, old and other-routine runs are not reported" || bad "false dead: $(cat "$FAKE/notify")"

# 6. Blocked row: the sweep sends nothing (tracker block sent the first notice; routine-daily lists it in the evening digest)
fresh h; blocked_json "2026-01-01T00:00Z" >"$FAKE/next.json"; sweep
[ "$RC" = 0 ] && [ ! -e "$FAKE/notify" ] && ok "blocked row: the sweep sends nothing" || bad "blocked: rc=$RC notify=$(cat "$FAKE/notify" 2>/dev/null)"

# 7. --dry-run: prints the decisions, starts nothing, sends nothing, writes no marker
fresh j; echo "$LEFT" >"$FAKE/next.json"; dead_agent >"$FAKE/agents.json"; sweep --dry-run
[ "$RC" = 0 ] && [ ! -e "$FAKE/started" ] && [ ! -e "$FAKE/notify" ] && [ ! -e "$FAKE/flush" ] && [ ! -e "$FAKE/state" ] && grep -q 'would start proj' "$FAKE/out" && grep -q 'would notify' "$FAKE/out" \
  && ok "--dry-run: decisions printed, no side effects (no --flush)" || bad "dry-run: rc=$RC flush=$(cat "$FAKE/flush" 2>/dev/null) out=$(cat "$FAKE/out")"

# 8. lane watchdog (T-240)
sw_json() { echo "$2" >"$FAKE/switch"; }   # sw_json <ignored> <off|paused|on>
READY='{"next":{"kind":"NEW","task":"T-5","type":"bug"},"leftover":[],"held":[],"blocked":[],"new":[],"notready":[]}'
lrow() { printf '{"run":"r%s","routine":"proj","project":"demo","start":"%s","end":"%s","result":"%s","why":"%s"}\n' "$RANDOM" "$(date -u -d "-$1 min" +%FT%TZ)" "$(date -u -d "-$1 min" +%FT%TZ)" "$2" "$3"; }
wsweep() { ROUTINE_SWITCH="$T/bin/fake-switch" sweep "$@"; }
adds() { lines tracker.log '^add '; }
fresh w; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 300 failed:stalled "no progress"; lrow 200 blocked:needs-you "waits on you"; } >"$FAKE/runs.jsonl"
wsweep
[ "$(adds)" = 1 ] && grep -q -- '--priority P1' "$FAKE/tracker.log" && grep -q 'Lane proj finished nothing in 24 h' "$FAKE/tracker.log" && grep -q 'failed:stalled: no progress' "$FAKE/tracker.log" && grep -q 'blocked:needs-you: waits on you' "$FAKE/tracker.log" \
  && ok "stalled on-lane: one P1 card with its last results" || bad "stalled lane: rc=$RC $(cat "$FAKE/tracker.log") out=$(cat "$FAKE/out")"
wsweep
[ "$(adds)" = 1 ] && ok "same UTC day: no second card" || bad "second card: $(cat "$FAKE/tracker.log")"
[ ! -e "$FAKE/notify" ] && [ ! -e "$FAKE/kinds" ] && ok "watchdog sends no Telegram" || bad "watchdog notified: $(cat "$FAKE/notify")"
fresh w2; echo "$READY" >"$FAKE/next.json"; sw_json x off; lrow 300 failed:stalled x >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && grep -q 'lane watchdog: proj: all routines switched off' "$FAKE/out" && ok "all routines off: no card" || bad "off lane: $(cat "$FAKE/tracker.log")"
fresh w3; echo "$READY" >"$FAKE/next.json"; sw_json x paused; lrow 300 failed:stalled x >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && ok "paused lane: no card" || bad "paused lane: $(cat "$FAKE/tracker.log")"
fresh w4; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; lrow 180 merged "T-4"; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && ok "merge 3 h ago: no card" || bad "merged lane: $(cat "$FAKE/tracker.log")"
fresh w10; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; lrow 60 done "T-4"; } >"$FAKE/runs.jsonl"
echo '[{"task":"T-99","title":"Lane proj finished nothing in 24 h","status":"Not started","type":"bug","notes":""}]' >"$FAKE/list.json"; wsweep
grep -q '^cancel T-99 .*--note' "$FAKE/tracker.log" && [ "$(adds)" = 0 ] && ok "lane finished a card again: its open stall card is closed" || bad "stale stall card: $(cat "$FAKE/tracker.log")"
fresh w12; echo "$READY" >"$FAKE/next.json"; sw_json x on; lrow 60 pr-open "T-99" >"$FAKE/runs.jsonl"
echo '[{"task":"T-99","title":"Lane proj finished nothing in 24 h","status":"Building","type":"bug","notes":""},{"task":"T-98","title":"Lane proj finished nothing in 24 h","status":"In review","type":"bug","notes":""}]' >"$FAKE/list.json"; wsweep
! grep -q '^cancel ' "$FAKE/tracker.log" && ok "a stall card a builder holds is not cancelled" || bad "held card cancelled: $(cat "$FAKE/tracker.log")"
fresh w11; echo "$READY" >"$FAKE/next.json"; sw_json x on; lrow 60 done "T-4" >"$FAKE/runs.jsonl"
echo '[{"task":"T-99","title":"Lane proj finished nothing in 24 h","status":"Not started","type":"bug","notes":""}]' >"$FAKE/list.json"; wsweep --dry-run
! grep -q '^cancel ' "$FAKE/tracker.log" && grep -q 'would close T-99' "$FAKE/out" && ok "--dry-run: says it would close, closes nothing" || bad "dry close: $(cat "$FAKE/tracker.log") $(cat "$FAKE/out")"
fresh w13; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; printf '{"run":"live","routine":"proj","project":"demo","start":"%s","end":null,"result":null}\n' "$(date -u -d '-20 min' +%FT%TZ)"; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && ok "a run 20 min old is still open: no card (T-307)" || bad "live run: $(cat "$FAKE/tracker.log")"
fresh w14; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; printf '{"run":"old","routine":"proj","project":"demo","start":"%s","end":null,"result":null}\n' "$(date -u -d '-8 hour' +%FT%TZ)"; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 1 ] && ok "an open row 8 h old is no live run: card filed" || bad "old open row: $(cat "$FAKE/tracker.log")"
fresh w15; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; lrow 90 idle "precheck: no work"; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && ok "last row idle within 24 h: the card turned ready after it, no card (T-307)" || bad "idle lane: $(cat "$FAKE/tracker.log")"
fresh w17; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 600 failed:stalled x; lrow 90 idle "session ran, nothing produced"; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 1 ] && ok "idle row from a session that produced nothing is a stall: card filed (T-307)" || bad "idle non-precheck: $(cat "$FAKE/tracker.log")"
fresh w16; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 1700 idle "precheck: no work"; lrow 300 failed:stalled x; } >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 1 ] && ok "idle row is not the latest: card filed" || bad "idle not latest: $(cat "$FAKE/tracker.log")"
fresh w5; sw_json x on; lrow 300 failed:stalled x >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 0 ] && ok "no ready card: no card" || bad "no ready card: $(cat "$FAKE/tracker.log")"
fresh w6; echo "$READY" >"$FAKE/next.json"; sw_json x on; { lrow 300 blocked:github "email_unverified"; lrow 100 blocked:github "email_unverified"; } >"$FAKE/runs.jsonl"
echo '[{"task":"T-70","title":"Token limit and github labels on the digest","status":"Not started","type":"bug","notes":""},{"task":"T-77","title":"GitHub refuses pushes from the VPS","status":"Not started","type":"bug","notes":"runs end blocked:github"}]' >"$FAKE/list.json"; wsweep
[ "$(adds)" = 0 ] && grep -q '^note T-77 ' "$FAKE/tracker.log" && ok "known cause with an open card: a note, no new card" || bad "known cause: $(cat "$FAKE/tracker.log")"
fresh w7; echo "$READY" >"$FAKE/next.json"; sw_json x on; lrow 300 blocked:limit "limit" >"$FAKE/runs.jsonl"; wsweep
[ "$(adds)" = 1 ] && ok "known cause with no open card: the lane card" || bad "known cause, no card: $(cat "$FAKE/tracker.log")"
fresh w9; echo "$READY" >"$FAKE/next.json"; sw_json x on; lrow 300 blocked:limit "limit" >"$FAKE/runs.jsonl"
echo '[{"task":"T-70","title":"Raise token limit on the digest","status":"Not started","type":"feature","notes":"x"}]' >"$FAKE/list.json"; wsweep
[ "$(adds)" = 1 ] && ! grep -q '^note ' "$FAKE/tracker.log" && ok "a card that only shares the word limit is not the cause card" || bad "loose cause match: $(cat "$FAKE/tracker.log")"
fresh w8; echo "$READY" >"$FAKE/next.json"; sw_json x on; lrow 300 failed:stalled x >"$FAKE/runs.jsonl"; wsweep --dry-run
[ "$(adds)" = 0 ] && [ ! -e "$FAKE/state" ] && grep -q 'would file a card: Lane proj finished nothing' "$FAKE/out" && ok "--dry-run: says it would file, writes nothing" || bad "watchdog dry-run: $(cat "$FAKE/out")"

# T-263: red CI on main: one P0 card per main sha
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/gh.log"
case "$1" in api) cat "$FAKE/runs.json" ;; run) printf 'FAIL: test_script_and_rules_line_limits\n' ;; esac
EOS
chmod +x "$T/bin/gh"
red_runs() { echo '{"workflow_runs":[{"id":9,"workflow_id":1,"name":"test","head_sha":"'"$1"'","conclusion":"'"$2"'","created_at":"2026-12-21T10:00:00Z","html_url":"u"}]}' >"$FAKE/runs.json"; }
fresh m1; red_runs aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa failure; CI_REPOS=acme/tools sweep
grep -q '^add --project agent-setup --type bug --priority P0' "$FAKE/tracker.log" && grep -q 'FAIL: test_script_and_rules_line_limits' "$FAKE/tracker.log" && ok "red main: one P0 card with the failing test" || bad "red main: rc=$RC $(cat "$FAKE/tracker.log") $(cat "$FAKE/out")"
CI_REPOS=acme/tools sweep
[ "$(adds)" = 1 ] && ok "same main sha: no second card" || bad "second card: $(cat "$FAKE/tracker.log")"
red_runs bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb failure; CI_REPOS=acme/tools sweep
[ "$(adds)" = 2 ] && ok "new main sha: a new card" || bad "new sha: $(cat "$FAKE/tracker.log")"
fresh m2; red_runs cccccccccccccccccccccccccccccccccccccccc success; CI_REPOS=acme/tools sweep
[ "$(adds)" = 0 ] && ok "green main: no card" || bad "green main: $(cat "$FAKE/tracker.log")"
fresh m3; red_runs dddddddddddddddddddddddddddddddddddddddd failure; CI_REPOS=acme/tools sweep --dry-run
[ "$(adds)" = 0 ] && grep -q 'would file a P0 card' "$FAKE/out" && ok "--dry-run: says it would file" || bad "m3 dry: $(cat "$FAKE/out")"

# a red staging deploy: the entry names the branch and the project that gets the card
fresh m4; red_runs eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee failure; CI_REPOS=acme/app:beta:demo sweep
grep -q 'actions/runs?branch=beta&' "$FAKE/gh.log" && grep -q '^add --project demo --type bug --priority P0 .*CI red on beta of app: test at eeeeeee' <(tr '\n' ' ' <"$FAKE/tracker.log"; echo) \
  && ok "repo:branch:project: reads that branch, files in that project" || bad "m4: $(cat "$FAKE/gh.log" "$FAKE/tracker.log")"
fresh m5; echo '{"workflow_runs":[{"id":9,"workflow_id":1,"name":"deploy","event":"push","head_sha":"f1","conclusion":"failure","created_at":"2026-12-21T10:00:00Z","html_url":"u"},
  {"id":10,"workflow_id":1,"name":"deploy","event":"schedule","head_sha":"f1","conclusion":"success","created_at":"2026-12-21T11:00:00Z","html_url":"u"},
  {"id":11,"workflow_id":2,"name":"nightly","event":"schedule","head_sha":"f1","conclusion":"failure","created_at":"2026-12-21T11:00:00Z","html_url":"u"}]}' >"$FAKE/runs.json"
CI_REPOS=acme/app:beta:demo sweep
[ "$(adds)" = 0 ] && ok "a later green scheduled run clears the red push; a schedule-only workflow files nothing" || bad "m5: $(cat "$FAKE/tracker.log")"

fresh m6; red_runs abababababababababababababababababababab failure; echo 'SWEEP_CI_REPOS="acme/app:beta:demo"' >"$FAKE/conf/routines.env"
( unset SWEEP_CI_REPOS; PATH="$T/bin:$PATH" SWEEP_NO_SUDO=1 SWEEP_CONF_DIR="$FAKE/conf" SWEEP_STATE_DIR="$FAKE/state" SWEEP_PROFILE_ENV="$T/profile-env" \
  SWEEP_HOME="$FAKE/home" bash "$SWEEP" >"$FAKE/out" 2>&1 )
grep -q '^add --project demo ' "$FAKE/tracker.log" && ok "the list is read from routines.env" || bad "m6: $(cat "$FAKE/tracker.log" "$FAKE/out")"

# T-380: runner shutdown on a push run reruns failed jobs once inside CI hours with no card or note
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/gh.log"
case "$1" in
  api)
    case "$2" in
      *actions/runs\?branch=beta*) cat "$FAKE/staging.json" ;;
      *actions/runs\?branch=*) cat "$FAKE/runs.json" ;;
      *actions/runs/*/jobs*) cat "$FAKE/jobs.json" ;;
      *check-runs/101/annotations) cat "$FAKE/ann101.json" ;;
      *check-runs/102/annotations) cat "$FAKE/ann102.json" ;;
      *branches/*) cat "$FAKE/branch.json" ;;
      *) echo '{}' ;;
    esac ;;
  run)
    if [ "${2:-}" = view ]; then printf 'FAIL: test_script_and_rules_line_limits\n'; fi ;;
esac
EOS
chmod +x "$T/bin/gh"
SHUT_ANN='[{"message":"The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled."}]'
ERR_ANN='[{"message":"Process completed with exit code 1."}]'
PROD_CONF='CODE_REPO=acme/app
BASE=beta
PROD_BRANCH=production
CI_HOURS="Mon-Fri 09:00-20:00 Asia/Kolkata"'
shut_world() { # shut_world <name> [head sha] [staging conclusion]
  local sha=fed10e40fed10e40fed10e40fed10e40fed10e40
  fresh "$1" "$PROD_CONF"
  printf '{"workflow_runs":[{"id":42,"workflow_id":1,"name":"Deploy","event":"push","head_sha":"%s","conclusion":"failure","created_at":"2026-12-28T13:50:00Z","html_url":"https://ci/42"}]}\n' "$sha" >"$FAKE/runs.json"
  echo '{"jobs":[{"id":101,"name":"Lint & format","conclusion":"failure"},{"id":102,"name":"Deploy","conclusion":"skipped"}]}' >"$FAKE/jobs.json"
  printf '%s\n' "$SHUT_ANN" >"$FAKE/ann101.json"
  echo '[]' >"$FAKE/ann102.json"
  printf '{"commit":{"sha":"%s"}}\n' "${2:-$sha}" >"$FAKE/branch.json"
  printf '{"workflow_runs":[{"id":7,"workflow_id":2,"name":"Deploy staging","event":"push","head_sha":"1111111111111111111111111111111111111111","conclusion":"%s","created_at":"2026-12-28T12:00:00Z","html_url":"https://ci/7"}]}\n' "${3:-success}" >"$FAKE/staging.json"
}
ssweep() { # ssweep <ISO UTC now> [args]
  local now=$1; shift
  SWEEP_NOW="$now" CI_REPOS=acme/app:production:demo sweep "$@"
}
reruns() { lines gh.log '^run rerun 42 -R acme/app --failed$'; }
notes_cnt() { lines tracker.log '^note '; }

# (1) inside CI hours: exactly one `gh run rerun <id> -R <repo> --failed` over two sweeps, no card or note
shut_world s1
ssweep 2026-12-29T10:00:00Z
s1_rc1=$RC
ssweep 2026-12-29T11:00:00Z
[ "$s1_rc1" = 0 ] && [ "$RC" = 0 ] && [ "$(reruns)" = 1 ] && [ "$(adds)" = 0 ] && [ "$(notes_cnt)" = 0 ] \
  && ok "T-380 shutdown in CI hours: one rerun over two sweeps, no card or note" \
  || bad "T-380 s1: rc1=$s1_rc1 rc2=$RC reruns=$(reruns) adds=$(adds) notes=$(notes_cnt) gh=$(cat "$FAKE/gh.log" 2>/dev/null) tr=$(cat "$FAKE/tracker.log" 2>/dev/null) out=$(cat "$FAKE/out")"

# (2) outside CI hours: left for the next sweep (no rerun, no card/note), then rerun once CI hours open
shut_world s2
ssweep 2026-12-29T16:00:00Z
s2_r1=$(reruns); s2_a1=$(adds); s2_n1=$(notes_cnt)
ssweep 2026-12-30T04:00:00Z
[ "$s2_r1" = 0 ] && [ "$s2_a1" = 0 ] && [ "$s2_n1" = 0 ] && [ "$(reruns)" = 1 ] && [ "$(adds)" = 0 ] && [ "$(notes_cnt)" = 0 ] \
  && ok "T-380 shutdown outside CI hours: deferred until next CI window" \
  || bad "T-380 s2: off=($s2_r1,$s2_a1,$s2_n1) on=($(reruns),$(adds),$(notes_cnt)) out=$(cat "$FAKE/out")"

# (3) normal red run (and mixed real failure + shutdown job) still files its P0 card, never reruns
shut_world s3
printf '%s\n' "$ERR_ANN" >"$FAKE/ann101.json"
ssweep 2026-12-29T10:00:00Z
[ "$(reruns)" = 0 ] && [ "$(adds)" = 1 ] && grep -q '^add --project demo --type bug --priority P0' "$FAKE/tracker.log" \
  && ok "T-380 normal red run: no rerun, still files P0 card" \
  || bad "T-380 s3: reruns=$(reruns) adds=$(adds) tr=$(cat "$FAKE/tracker.log" 2>/dev/null)"

shut_world s3b
echo '{"jobs":[{"id":101,"name":"Lint & format","conclusion":"failure"},{"id":102,"name":"Unit tests","conclusion":"failure"}]}' >"$FAKE/jobs.json"
printf '%s\n' "$ERR_ANN" >"$FAKE/ann102.json"
ssweep 2026-12-29T10:00:00Z
[ "$(reruns)" = 0 ] && [ "$(adds)" = 1 ] \
  && ok "T-380 shutdown + real job failure: no rerun, files P0 card" \
  || bad "T-380 s3b: reruns=$(reruns) adds=$(adds) tr=$(cat "$FAKE/tracker.log" 2>/dev/null)"

# (4a) sha is no longer the branch head: not rerun, no card or note
shut_world s4a 9999999999999999999999999999999999999999
ssweep 2026-12-29T10:00:00Z
[ "$(reruns)" = 0 ] && [ "$(adds)" = 0 ] && [ "$(notes_cnt)" = 0 ] \
  && ok "T-380 stale sha: not rerun, no card or note" \
  || bad "T-380 s4a: reruns=$(reruns) adds=$(adds) notes=$(notes_cnt) out=$(cat "$FAKE/out")"

# (4b) production run while staging deploy is red (T-373): not rerun, no card or note
shut_world s4b fed10e40fed10e40fed10e40fed10e40fed10e40 failure
ssweep 2026-12-29T10:00:00Z
[ "$(reruns)" = 0 ] && [ "$(adds)" = 0 ] && [ "$(notes_cnt)" = 0 ] \
  && ok "T-380 prod shutdown while staging red: not rerun, no card or note" \
  || bad "T-380 s4b: reruns=$(reruns) adds=$(adds) notes=$(notes_cnt) out=$(cat "$FAKE/out")"

# (5) --dry-run inside CI hours: says it would rerun, does nothing
shut_world s5
ssweep 2026-12-29T10:00:00Z --dry-run
[ "$(reruns)" = 0 ] && [ "$(adds)" = 0 ] && [ ! -e "$FAKE/state" ] && grep -q 'would rerun failed jobs of Deploy (42)' "$FAKE/out" \
  && ok "T-380 --dry-run: prints rerun decision, no side effects" \
  || bad "T-380 s5: reruns=$(reruns) adds=$(adds) out=$(cat "$FAKE/out")"

[ "$fails" = 0 ] && { echo "all passed"; exit 0; } || { echo "$fails failed"; exit 1; }
