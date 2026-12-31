#!/bin/bash
# Runs routines/bin/pr-watch against a fake gh, pr-automerge, tracker and claude-notify. No network, no tokens.
# State machine: pending -> green -> merged; pending -> red -> rerun -> red -> noted. (The Stop hook side is in test-verdict-stop.sh.)
# Usage: bash routines/tests/test-pr-watch.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PW="$HERE/../bin/pr-watch"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin" "$T/state" "$T/fake"
export FAKE="$T/fake" PR_WATCH_DIR="$T/state" PR_WATCH_AUTOMERGE="$T/bin/pr-automerge" PR_WATCH_RERUN_GRACE=0 PATH="$T/bin:$PATH"

# gh: `pr view <n>` prints $FAKE/pr-<n>.json (or just the field asked with --jq); `run rerun` logs to $FAKE/reruns.
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/gh.log"
case "$1 $2" in
  "pr view") f="$FAKE/pr-$3.json"; [ -f "$f" ] || exit 1
    if [[ "$*" == *--jq* ]]; then jq -r .headRefOid "$f"; else cat "$f"; fi ;;
  api\ repos/*/pulls/*) n="${2##*/}"; f="$FAKE/pr-$n.json"; [ -f "$f" ] || exit 1
    jq -c '{state: (if .state == "OPEN" then "open" else "closed" end), merged: (.state == "MERGED"), head: {sha: .headRefOid}}' "$f" ;;
  "run view") f="$FAKE/runnotes-$3"; [[ "$*" != *--log-failed* ]] || f="$FAKE/runlog-$3"; [ -f "$f" ] || exit 1; cat "$f" ;;
  "pr checks") [ -f "$FAKE/checks-$3.json" ] && { cat "$FAKE/checks-$3.json"; [ ! -f "$FAKE/checks-rc" ] || exit "$(cat "$FAKE/checks-rc")"; } || exit 1 ;;
  "run rerun") [ ! -f "$FAKE/rerun-fail" ] || exit 1; echo "$3 $*" >>"$FAKE/reruns" ;;
  *) echo "fake gh: $*" >&2; exit 2 ;;
esac
EOS
cat >"$T/bin/pr-automerge" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/automerge"
[ -f "$FAKE/am-out" ] && cat "$FAKE/am-out"
[ -f "$FAKE/am-fail" ] && exit 1; exit 0
EOS
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/tracker"
[ "${1:-}" = requeue ] && [ -f "$FAKE/requeue-rc" ] && exit "$(cat "$FAKE/requeue-rc")"
# block-rc: block always exits that code. The real tracker's refusals are in test_tracker_requeue.py
[ "${1:-}" = block ] && [ -f "$FAKE/block-rc" ] && exit "$(cat "$FAKE/block-rc")"
exit 0
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
k=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }
echo "$k" >>"$FAKE/kinds"
printf '%s\n' "$1" >>"$FAKE/notify"; echo sent
EOS
chmod +x "$T/bin/"*

SHA=0123456789abcdef0123456789abcdef01234567
SHA2=fedcba9876543210fedcba9876543210fedcba98
green='[{"__typename":"CheckRun","name":"test","workflowName":"test","status":"COMPLETED","conclusion":"SUCCESS","detailsUrl":"https://github.com/a/b/actions/runs/11/job/1"}]'
red='[{"__typename":"CheckRun","name":"test","workflowName":"test","status":"COMPLETED","conclusion":"FAILURE","detailsUrl":"https://github.com/a/b/actions/runs/77/job/1"}]'
pend='[{"__typename":"CheckRun","name":"test","workflowName":"test","status":"IN_PROGRESS","conclusion":"","detailsUrl":"https://github.com/a/b/actions/runs/77/job/1"}]'
setpr() { # setpr <n> <state> <sha> <rollup>
  jq -nc --arg s "$2" --arg h "$3" --argjson r "$4" '{state:$s, headRefOid:$h, statusCheckRollup:$r}' >"$FAKE/pr-$1.json"; }
st() { jq -r .state "$T/state/acme_app-$1.json"; }
lines() { [ -f "$FAKE/$1" ] && wc -l <"$FAKE/$1" | tr -d ' ' || echo 0; }
tick() { bash "$PW" tick >"$T/out" 2>&1; }

# --- add / has / rm
setpr 1 OPEN $SHA "$pend"
bash "$PW" add 1 -R acme/app --then merge >/dev/null 2>&1 && ok "add registers a PR" || bad "add failed"
bash "$PW" has 1 -R acme/app && ok "has: exit 0 for a watched PR" || bad "has missed the entry"
bash "$PW" has 2 -R acme/app && bad "has: exit 0 for an unwatched PR" || ok "has: exit 1 for an unwatched PR"
[ "$(jq -r .sha "$T/state/acme_app-1.json")" = $SHA ] && ok "head sha recorded at add time" || bad "sha not recorded"
bash "$PW" add 1 -R acme/app >/dev/null 2>&1 && bad "add without --then accepted" || ok "add needs --then"
bash "$PW" add 9 -R acme/app --then merge >/dev/null 2>&1 && bad "add of an unreadable PR accepted" || ok "add refuses a PR gh cannot read"
bash "$PW" add 1 -R acme/app --then merge --task T-5 >/dev/null 2>&1 && bad "--task without --project accepted" || ok "--task needs --project"

# --- pending -> green -> merged, only through pr-automerge
tick
[ "$(st 1)" = pending ] && [ "$(lines automerge)" = 0 ] && ok "pending checks: nothing happens" || bad "pending checks acted: $(cat "$T/out")"
setpr 1 OPEN $SHA "$green"; tick
[ "$(st 1)" = merged ] && ok "green: state merged" || bad "green did not merge: $(cat "$T/out")"
[ "$(cat "$FAKE/automerge")" = "1 -R acme/app --sha $SHA" ] && ok "merged through pr-automerge <n> -R <repo> --sha <head>" || bad "automerge args: $(cat "$FAKE/automerge")"
tick; [ "$(lines automerge)" = 1 ] && ok "a merged entry is not merged twice" || bad "merged entry re-ran pr-automerge"
bash "$PW" has 1 -R acme/app && ok "merged entry still answers has (the hook runs after the merge too)" || bad "merged entry vanished"

# --- green but pr-automerge says no: stays pending, retried on the next tick
: >"$FAKE/am-fail"; echo "pr-automerge: acme/app#3: merge state BEHIND" >"$FAKE/am-out"
setpr 3 OPEN $SHA "$green"; bash "$PW" add 3 -R acme/app --then merge >/dev/null 2>&1; tick
[ "$(st 3)" = pending ] && grep -q "BEHIND" "$T/out" && ok "refused by pr-automerge: stays pending, reason logged" || bad "refusal handling: $(cat "$T/out")"
rm -f "$FAKE/am-fail" "$FAKE/am-out"; tick
[ "$(st 3)" = merged ] && ok "merges on a later tick once pr-automerge agrees" || bad "no merge on retry"

# --- pending -> red -> rerun -> red -> noted (tracker note + one ping)
rm -f "$FAKE/notify" "$FAKE/tracker"
setpr 4 OPEN $SHA "$pend"; bash "$PW" add 4 -R acme/app --then merge --task T-112 --project agent-setup >/dev/null 2>&1
setpr 4 OPEN $SHA "$red"; tick
[ "$(jq -r .reruns "$T/state/acme_app-4.json")" = 1 ] && grep -q "^77 run rerun 77 -R acme/app --failed" "$FAKE/reruns" && ok "first red: failed run 77 rerun once" || bad "first red: $(cat "$T/out") $(cat "$FAKE/reruns" 2>&1)"
[ ! -f "$FAKE/notify" ] && ok "first red: no ping" || bad "first red pinged"
setpr 4 OPEN $SHA "$pend"; tick; [ "$(lines reruns)" = 1 ] && ok "rerun in progress: left alone" || bad "acted during the rerun"
setpr 4 OPEN $SHA "$red"; tick
[ "$(st 4)" = noted ] && ok "second red: state noted" || bad "second red: $(cat "$T/out")"
grep -q "^note --project agent-setup T-112 --label Evidence" "$FAKE/tracker" && ok "second red: tracker row noted as Evidence" || bad "tracker: $(cat "$FAKE/tracker" 2>&1)"
[ "$(lines notify)" = 1 ] && [ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = log ] && ok "second red: one ping (--kind log)" || bad "pings: $(lines notify) kind=$(cat "$FAKE/kinds" 2>/dev/null)"
tick; tick; [ "$(lines notify)" = 1 ] && [ "$(lines reruns)" = 1 ] && ok "noted entry: no more pings or reruns" || bad "noted entry acted again"

# --- red without a task: ping only
rm -f "$FAKE/tracker"; setpr 5 OPEN $SHA "$pend"; bash "$PW" add 5 -R acme/app --then merge >/dev/null 2>&1
setpr 5 OPEN $SHA "$red"; tick; tick
[ "$(st 5)" = noted ] && [ ! -f "$FAKE/tracker" ] && ok "no task: pinged, tracker untouched" || bad "no-task red: state $(st 5) $(cat "$T/out")"

# --- T-239: a red after the rerun goes back to its builder (tracker requeue), once per head sha
printf '%s\n' "test	Run tests	2026-12-19T10:00:00.0000000Z ##[group]Run pytest" \
  "test	Run tests	2026-12-19T10:00:01.0000000Z FAILED tests/test_x.py::test_y - assert 1 == 2" >"$FAKE/runlog-77"
reds() { # reds <n> <task>: add a watched PR with a task, red, rerun, red again
  setpr "$1" OPEN $SHA "$pend"; bash "$PW" add "$1" -R acme/app --then merge --task "$2" --project agent-setup >/dev/null 2>&1
  setpr "$1" OPEN $SHA "$red"; tick; tick; }
rm -f "$FAKE/tracker" "$FAKE/notify" "$FAKE/requeue-rc"
reds 30 T-300
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 1 ] && grep -q "^requeue --project agent-setup T-300 --note Fix red check test on 0123456: FAILED tests/test_x.py::test_y" "$FAKE/tracker" \
  && ok "red after rerun: one tracker requeue with check, sha7 and first failing line" || bad "requeue: $(cat "$FAKE/tracker" 2>&1) $(cat "$T/out")"
[ "$(jq -r .requeued_sha "$T/state/acme_app-30.json")" = $SHA ] && ok "requeued_sha recorded" || bad "requeued_sha missing"
! grep -q '^block ' "$FAKE/tracker" && ok "normal red: no block" || bad "normal red blocked"
tick; tick; [ "$(grep -c '^requeue ' "$FAKE/tracker")" = 1 ] && ok "noted entry: no second requeue" || bad "requeued again"
# the same sha seen again (state reset by hand) is not requeued twice
jq -c '.state = "pending" | .reruns = 1 | .rerun_at = 0' "$T/state/acme_app-30.json" >"$T/s.json" && mv "$T/s.json" "$T/state/acme_app-30.json"; tick
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 1 ] && [ "$(st 30)" = noted ] && ok "same head sha: no second requeue, entry stays noted" || bad "second requeue on same sha: $(cat "$FAKE/tracker")"

# a refused requeue (row done, parked, blocked or held: exit 2) leaves the note and the ping only
rm -f "$FAKE/tracker" "$FAKE/notify"; echo 2 >"$FAKE/requeue-rc"
reds 31 T-301
[ "$(st 31)" = noted ] && [ "$(lines notify)" = 1 ] && grep -q '^note ' "$FAKE/tracker" && [ -z "$(jq -r '.requeued_sha // ""' "$T/state/acme_app-31.json")" ] \
  && ok "requeue refused (exit 2): note and ping only, state noted" || bad "refused requeue: $(cat "$FAKE/tracker") $(cat "$T/out")"
# the refusal is usually the builder's claim still inside its lease: retried after PR_WATCH_HANDBACK_RETRY while the head stays red
[ "$(jq -r '.handback_at // 0' "$T/state/acme_app-31.json")" -gt 0 ] && ok "refused requeue: retry time recorded" || bad "no handback_at after a refused requeue"
rm -f "$FAKE/requeue-rc"; tick
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 1 ] && ok "retry not due: no second requeue yet" || bad "retried before due: $(cat "$FAKE/tracker")"
PR_WATCH_NOW=$(( $(date +%s) + 4000 )) bash "$PW" tick >"$T/out" 2>&1
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 2 ] && [ "$(jq -r .requeued_sha "$T/state/acme_app-31.json")" = $SHA ] \
  && [ "$(jq -r '.handback_at // "none"' "$T/state/acme_app-31.json")" = none ] && [ "$(lines notify)" = 1 ] \
  && ok "retry due and the lease is over: requeued once, requeued_sha set, no second ping" || bad "retry: $(cat "$FAKE/tracker") $(cat "$T/out")"
PR_WATCH_NOW=$(( $(date +%s) + 9000 )) bash "$PW" tick >"$T/out" 2>&1
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 2 ] && ok "after a successful retry: no further requeue" || bad "requeued again after retry"
# a refused requeue whose PR then goes green drops the retry
rm -f "$FAKE/tracker" "$FAKE/notify"; echo 2 >"$FAKE/requeue-rc"
reds 34 T-304
rm -f "$FAKE/requeue-rc"; setpr 34 OPEN $SHA "$green"
PR_WATCH_NOW=$(( $(date +%s) + 4000 )) bash "$PW" tick >"$T/out" 2>&1
[ "$(grep -c '^requeue ' "$FAKE/tracker")" = 1 ] && [ "$(jq -r '.handback_at // "none"' "$T/state/acme_app-34.json")" = none ] \
  && ok "no longer red: the retry is dropped, no requeue" || bad "green after refusal: $(cat "$FAKE/tracker") $(cat "$T/out")"

# a failing test that prints the billing words in its log is a normal red
rm -f "$FAKE/tracker" "$FAKE/notify"
echo "FAILED tests/test_pay.py::test_cap - spending limit exceeded, the job was not started because payments failed" >"$FAKE/runlog-77"
echo "X test: Process completed with exit code 1." >"$FAKE/runnotes-77"
reds 37 T-307
[ "$(grep -c '^requeue .*Fix red check' "$FAKE/tracker")" = 1 ] && ! grep -q '^block ' "$FAKE/tracker" && ok "billing words in a test log: handed back, not an outage" || bad "log words: $(cat "$FAKE/tracker")"

# billing outage: the row is freed (requeue), then one block with the shared cause
rm -f "$FAKE/tracker" "$FAKE/notify" "$FAKE/runlog-77"
echo "X The job was not started because recent account payments have failed or your spending limit needs to be increased. Please check the 'Billing & plans' section in your settings" >"$FAKE/runnotes-77"
reds 32 T-302
[ "$(grep -c '^block ' "$FAKE/tracker")" = 1 ] && grep '^block ' "$FAKE/tracker" | grep -q -- "--needs founder" \
  && grep '^block ' "$FAKE/tracker" | grep -q -- "--class money" && grep '^block ' "$FAKE/tracker" | grep -q -- "--cause app-ci-billing" \
  && ! grep -q 'Fix red check' "$FAKE/tracker" && [ "$(lines notify)" = 0 ] && ok "billing red: one block --needs founder --class money --cause app-ci-billing, no hand-back" || bad "billing: $(cat "$FAKE/tracker")"
tick; tick; [ "$(grep -c '^block ' "$FAKE/tracker")" = 1 ] && ok "billing red: blocked once" || bad "blocked twice"
# a held or closed row: the requeue is refused, so no block at all; retried after HANDBACK_RETRY, then it lands
rm -f "$FAKE/tracker" "$FAKE/notify"; echo 2 >"$FAKE/requeue-rc"
reds 36 T-306
! grep -q '^block ' "$FAKE/tracker" && grep -q '^note ' "$FAKE/tracker" && [ "$(jq -r '.requeued_sha // "none"' "$T/state/acme_app-36.json")" = none ] && [ "$(jq -r '.handback_at // 0' "$T/state/acme_app-36.json")" -gt 0 ] \
  && ok "billing red on a row requeue refuses: note only, no block, retry set" || bad "refused block: $(cat "$FAKE/tracker") $(cat "$T/state/acme_app-36.json")"
rm -f "$FAKE/requeue-rc"
PR_WATCH_NOW=$(( $(date +%s) + 4000 )) bash "$PW" tick >"$T/out" 2>&1
[ "$(jq -r .requeued_sha "$T/state/acme_app-36.json")" = $SHA ] && [ "$(grep -c '^block ' "$FAKE/tracker")" = 1 ] \
  && ok "billing block retried once due: lands" || bad "block retry: $(cat "$FAKE/tracker") $(cat "$T/out")"
# a repo name the old slug broke on: digits first, '_.' runs
grep -q -- '--cause app-ci-billing' <<<"$(grep '^block ' "$FAKE/tracker")" && ok "cause slug unchanged for a plain repo" || bad "slug: $(cat "$FAKE/tracker")"
rm -f "$FAKE/runnotes-77"
printf '%s\n' "FAILED tests/test_x.py::test_y" >"$FAKE/runlog-77"

# no --task: today's ping, tracker untouched
rm -f "$FAKE/tracker" "$FAKE/notify"; setpr 33 OPEN $SHA "$pend"; bash "$PW" add 33 -R acme/app --then merge >/dev/null 2>&1
setpr 33 OPEN $SHA "$red"; tick; tick
[ "$(st 33)" = noted ] && [ ! -f "$FAKE/tracker" ] && [ "$(lines notify)" = 1 ] && ok "no task: ping only, no requeue or block" || bad "no-task: $(cat "$FAKE/tracker" 2>&1)"

# --- rerun grace: a red seen right after a rerun may still be the old run
export PR_WATCH_RERUN_GRACE=3600
setpr 6 OPEN $SHA "$pend"; bash "$PW" add 6 -R acme/app --then merge >/dev/null 2>&1
setpr 6 OPEN $SHA "$red"; tick; tick
[ "$(jq -r .state "$T/state/acme_app-6.json")" = pending ] && ok "red inside the grace window after a rerun: waits" || bad "grace ignored"
export PR_WATCH_RERUN_GRACE=0

# --- a push resets the story
setpr 6 OPEN $SHA2 "$pend"; tick
[ "$(jq -r '.sha + " " + (.reruns|tostring)' "$T/state/acme_app-6.json")" = "$SHA2 0" ] && ok "new head sha: reruns reset, new commit watched" || bad "head move: $(cat "$T/out")"

# --- promote on a repo without :promote
rm -f "$FAKE/notify"; : >"$FAKE/am-fail"; echo "pr-automerge: acme/app#7: promotion into main is not opted in (owner/repo:promote)" >"$FAKE/am-out"
setpr 7 OPEN $SHA "$green"; bash "$PW" add 7 -R acme/app --then promote >/dev/null 2>&1; tick
[ "$(st 7)" = noted ] && grep -q "lacks :promote" "$FAKE/notify" && ok "promote without :promote: noted, one ping" || bad "promote: $(cat "$T/out")"
rm -f "$FAKE/am-fail" "$FAKE/am-out"

# --- closed and merged-elsewhere PRs, expiry, pruning
setpr 8 CLOSED $SHA "$pend"; bash "$PW" add 8 -R acme/app --then merge >/dev/null 2>&1; tick
[ "$(st 8)" = closed ] && ok "closed PR: entry closed" || bad "closed PR: $(st 8)"
setpr 10 MERGED $SHA "$green"; bash "$PW" add 10 -R acme/app --then merge >/dev/null 2>&1; tick
[ "$(st 10)" = merged ] && [ "$(lines automerge)" = 4 ] && ok "PR merged by someone else: marked merged, no pr-automerge call" || bad "merged elsewhere: $(st 10)"
rm -f "$FAKE/notify"; setpr 11 OPEN $SHA "$pend"; bash "$PW" add 11 -R acme/app --then merge >/dev/null 2>&1
jq -c '.added_at = 1' "$T/state/acme_app-11.json" >"$T/x" && mv "$T/x" "$T/state/acme_app-11.json"; tick
[ "$(st 11)" = expired ] && [ "$(lines notify)" = 1 ] && ok "older than 48 h: one ping, expired" || bad "expiry: $(st 11) pings=$(lines notify)"
tick; [ "$(lines notify)" = 1 ] && ok "expired: pinged once only" || bad "expiry pinged again"
jq -c '.ended_at = 1' "$T/state/acme_app-11.json" >"$T/x" && mv "$T/x" "$T/state/acme_app-11.json"; tick
[ ! -f "$T/state/acme_app-11.json" ] && ok "finished entries are pruned after 24 h" || bad "no pruning"

# T-258: an expired or closed-unmerged watch requeues its row with the reason; one without a task touches nothing
rm -f "$FAKE/tracker" "$FAKE/notify"; setpr 12 OPEN $SHA "$pend"; bash "$PW" add 12 -R acme/app --then merge --task T-58 --project proj-x >/dev/null 2>&1
jq -c '.added_at = 1' "$T/state/acme_app-12.json" >"$T/x" && mv "$T/x" "$T/state/acme_app-12.json"; tick
grep -q 'requeue --project proj-x T-58 --note pr-watch: acme/app#12 expired' "$FAKE/tracker" && ok "expiry requeues the row with the reason" || bad "expiry requeue: $(cat "$FAKE/tracker" 2>&1)"
tick; [ "$(grep -c 'requeue' "$FAKE/tracker")" = 1 ] && ok "expiry requeues once" || bad "expiry requeued again"
rm -f "$FAKE/tracker"; setpr 13 CLOSED $SHA "$pend"; bash "$PW" add 13 -R acme/app --then merge --task T-59 --project proj-x >/dev/null 2>&1; tick
grep -q 'requeue --project proj-x T-59 --note pr-watch: acme/app#13 closed without merging' "$FAKE/tracker" && ok "closed unmerged PR requeues the row" || bad "closed requeue: $(cat "$FAKE/tracker" 2>&1)"
rm -f "$FAKE/tracker"; setpr 14 OPEN $SHA "$pend"; bash "$PW" add 14 -R acme/app --then merge >/dev/null 2>&1
jq -c '.added_at = 1' "$T/state/acme_app-14.json" >"$T/x" && mv "$T/x" "$T/state/acme_app-14.json"; tick
[ ! -f "$FAKE/tracker" ] && ok "expiry without a task: no tracker call" || bad "taskless expiry called tracker"

# --- concurrent ticks: the second one backs off while the first holds the lock
if command -v flock >/dev/null 2>&1; then
  ( exec 9>"$T/state/.lock"; flock -n 9 || exit 1; sleep 1 ) & sleep 0.3
  bash "$PW" tick >"$T/out3" 2>&1; wait
  grep -q "another tick is running" "$T/out3" && ok "a tick backs off while another holds the lock" || bad "no flock: $(cat "$T/out3")"
else echo "skip flock test (no flock here)"; fi

# --- rm
bash "$PW" rm 3 -R acme/app >/dev/null 2>&1; bash "$PW" has 3 -R acme/app && bad "rm left the entry" || ok "rm removes an entry"

# --- CI_HOURS: weekend survival, never-started CANCELLED, on-seconds TTL, malformed value (T-205)
mkdir -p "$T/confs"
printf 'CI_HOURS="Mon-Fri 09:00-18:00 Asia/Kolkata"\n' >"$T/confs/01-orphan.conf"
printf 'CODE_REPO=nohours/repo\n' >"$T/confs/02-nohours.conf"
printf 'CODE_REPO=acme/app\nCI_HOURS="Mon-Fri 09:00-18:00 Asia/Kolkata"\n' >"$T/confs/03-app.conf"
printf 'CODE_REPO=bad/repo\nCI_HOURS="Funday 99:00-100:00 Mars/Base"\n' >"$T/confs/04-bad.conf"
export PR_WATCH_CONF_DIR="$T/confs"
setpr_repo() { # setpr_repo <repo_slug> <n> <state> <sha> <rollup>
  jq -nc --arg s "$3" --arg h "$4" --argjson r "$5" '{state:$s, headRefOid:$h, statusCheckRollup:$r}' >"$FAKE/pr-$2.json"; }
st_r() { jq -r .state "$T/state/${1//\//_}-$2.json"; }
queued='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"QUEUED","conclusion":"","startedAt":"2026-12-18T13:00:00Z","completedAt":null,"detailsUrl":"https://github.com/acme/app/actions/runs/202/job/1"}]'
ns_multi='[
  {"__typename":"CheckRun","name":"lint","workflowName":"lint","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-18T13:00:00Z","completedAt":"2026-12-18T13:02:00Z","detailsUrl":"https://github.com/acme/app/actions/runs/200/job/1"},
  {"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-18T12:00:00Z","completedAt":"2026-12-18T12:05:00Z","detailsUrl":"https://github.com/acme/app/actions/runs/201/job/1"},
  {"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-18T21:24:09Z","completedAt":"2026-12-19T21:24:10Z","detailsUrl":"https://github.com/acme/app/actions/runs/202/job/1"},
  {"__typename":"CheckRun","name":"build","workflowName":"build","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-18T21:24:09Z","completedAt":"2026-12-19T21:24:10Z","detailsUrl":"https://github.com/acme/app/actions/runs/203/job/1"}
]'
FRI_1830=1797598800; SAT_0300=1797629400; SUN_0300=1797715800; SUN_1500=1797759000
MON_0855=1797823500; MON_0905=1797824100; MON_0910=1797824400; MON_1000=1797827400
TUE_0905=1797910500; NEXT_MON_1159=1798439340; NEXT_MON_1201=1798439460
WALL_48H1M=$((FRI_1830 + 172860))

# PR 20: register Fri 18:30 IST, cancelled Sat, ticks through weekend do nothing, Mon 09:05 reruns each newest never-started run once (no --failed), green -> merged
rm -f "$FAKE/notify" "$FAKE/reruns" "$FAKE/automerge" "$T/state/"*.json
setpr_repo acme/app 20 OPEN $SHA "$queued"
PR_WATCH_NOW=$FRI_1830 bash "$PW" add 20 -R acme/app --then merge >/dev/null 2>&1
PR_WATCH_NOW=$SAT_0300 tick
setpr_repo acme/app 20 OPEN $SHA "$ns_multi"
PR_WATCH_NOW=$SUN_0300 tick; PR_WATCH_NOW=$SUN_1500 tick; PR_WATCH_NOW=$MON_0855 tick
[ "$(st_r acme/app 20)" = pending ] && [ "$(lines reruns)" = 0 ] && [ "$(lines notify)" = 0 ] \
  && ok "weekend off-hours: 24h cancelled waits, no rerun, no ping" || bad "weekend off-hours: state=$(st_r acme/app 20) reruns=$(lines reruns) notify=$(lines notify) out=$(cat "$T/out")"
PR_WATCH_NOW=$MON_0905 tick
[ "$(lines reruns)" = 2 ] && grep -qx "202 run rerun 202 -R acme/app" "$FAKE/reruns" && grep -qx "203 run rerun 203 -R acme/app" "$FAKE/reruns" \
  && ! grep -q -- "200\|201\|--failed" "$FAKE/reruns" && [ "$(jq -r .reruns "$T/state/acme_app-20.json")" = 0 ] && [ "$(lines notify)" = 0 ] \
  && ok "Mon 09:05: reruns newest never-started runs 202 & 203 without --failed, ignores green 200 & superseded 201, keeps reruns=0" \
  || bad "Mon 09:05: reruns=$(cat "$FAKE/reruns" 2>&1) count=$(jq -r .reruns "$T/state/acme_app-20.json") notify=$(lines notify) out=$(cat "$T/out")"
PR_WATCH_NOW=$MON_0910 tick
[ "$(lines reruns)" = 2 ] && [ "$(lines notify)" = 0 ] && ok "second tick in same on-period: does not rerun again" || bad "same period rerun: $(cat "$FAKE/reruns" 2>&1)"
setpr_repo acme/app 20 OPEN $SHA "$green"; PR_WATCH_NOW=$MON_1000 tick
[ "$(st_r acme/app 20)" = merged ] && [ "$(lines automerge)" = 1 ] && ok "green after weekend rerun: merged" || bad "green after rerun: $(st_r acme/app 20) out=$(cat "$T/out")"

# PR 21: never-started rerun does not spend real rerun; real FAILURE on same repo still stops after one rerun
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
ns_one='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-18T21:24:09Z","completedAt":"2026-12-19T21:24:10Z","detailsUrl":"https://github.com/acme/app/actions/runs/211/job/1"}]'
fail_one='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"FAILURE","startedAt":"2026-12-21T03:36:00Z","completedAt":"2026-12-21T03:38:00Z","detailsUrl":"https://github.com/acme/app/actions/runs/212/job/1"}]'
setpr_repo acme/app 21 OPEN $SHA "$ns_one"
PR_WATCH_NOW=$FRI_1830 bash "$PW" add 21 -R acme/app --then merge >/dev/null 2>&1
PR_WATCH_NOW=$MON_0905 tick
setpr_repo acme/app 21 OPEN $SHA "$fail_one"
PR_WATCH_NOW=$MON_0910 tick
[ "$(jq -r .reruns "$T/state/acme_app-21.json")" = 1 ] && grep -qx "212 run rerun 212 -R acme/app --failed" "$FAKE/reruns" && [ "$(lines notify)" = 0 ] \
  && ok "real red after never-started rerun: still gets its one --failed rerun" || bad "real red after ns: $(cat "$FAKE/reruns" 2>&1) out=$(cat "$T/out")"
PR_WATCH_NOW=$MON_0910 tick
[ "$(st_r acme/app 21)" = noted ] && [ "$(lines notify)" = 1 ] && [ "$(lines reruns)" = 2 ] \
  && ok "real red on CI_HOURS repo: stops after one rerun" || bad "real red stop: state=$(st_r acme/app 21) notify=$(lines notify) reruns=$(lines reruns)"

# PR 22: non-24h CANCELLED newest check is red and failed_runs() includes CANCELLED
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
short_cancel='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-21T03:00:00Z","completedAt":"2026-12-21T03:05:00Z","detailsUrl":"https://github.com/acme/app/actions/runs/221/job/1"}]'
setpr_repo acme/app 22 OPEN $SHA "$short_cancel"
PR_WATCH_NOW=$MON_0905 bash "$PW" add 22 -R acme/app --then merge >/dev/null 2>&1
PR_WATCH_NOW=$MON_0905 tick
grep -qx "221 run rerun 221 -R acme/app --failed" "$FAKE/reruns" && [ "$(jq -r .reruns "$T/state/acme_app-22.json")" = 1 ] \
  && ok "short CANCELLED newest check: failed_runs includes it, rerun is real (--failed)" || bad "short cancel: $(cat "$FAKE/reruns" 2>&1) out=$(cat "$T/out")"
PR_WATCH_NOW=$MON_0910 tick
[ "$(st_r acme/app 22)" = noted ] && [ "$(lines notify)" = 1 ] && ok "short CANCELLED second tick: noted" || bad "short cancel noted: $(st_r acme/app 22)"

# PR 23: 48 h TTL counts only on-seconds for repo with CI_HOURS
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
setpr_repo acme/app 23 OPEN $SHA "$queued"
PR_WATCH_NOW=$FRI_1830 bash "$PW" add 23 -R acme/app --then merge >/dev/null 2>&1
PR_WATCH_NOW=$NEXT_MON_1159 tick
[ "$(st_r acme/app 23)" = pending ] && [ "$(lines notify)" = 0 ] && ok "CI_HOURS TTL: 47h59m on-time still pending" || bad "CI_HOURS TTL before: $(st_r acme/app 23) notify=$(lines notify)"
PR_WATCH_NOW=$NEXT_MON_1201 tick
[ "$(st_r acme/app 23)" = expired ] && [ "$(lines notify)" = 1 ] && ok "CI_HOURS TTL: 48h01m on-time expires" || bad "CI_HOURS TTL after: $(st_r acme/app 23) notify=$(lines notify)"

# PR 24: repo without CI_HOURS (even after another conf set CI_HOURS) still expires after 48 h wall time
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
setpr_repo nohours/repo 24 OPEN $SHA "$queued"
PR_WATCH_NOW=$FRI_1830 bash "$PW" add 24 -R nohours/repo --then merge >/dev/null 2>&1
PR_WATCH_NOW=$WALL_48H1M tick
[ "$(st_r nohours/repo 24)" = expired ] && [ "$(lines notify)" = 1 ] && ok "no CI_HOURS (env emptied between confs): expires after 48 h wall time" || bad "no CI_HOURS TTL: $(st_r nohours/repo 24) notify=$(lines notify)"

# PR 25: malformed CI_HOURS prints one stderr line and behaves as today (48 h wall time)
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
setpr_repo bad/repo 25 OPEN $SHA "$queued"
PR_WATCH_NOW=$FRI_1830 bash "$PW" add 25 -R bad/repo --then merge >/dev/null 2>&1
PR_WATCH_NOW=$WALL_48H1M bash "$PW" tick >"$T/bad.out" 2>"$T/bad.err"
[ "$(st_r bad/repo 25)" = expired ] && [ "$(lines notify)" = 1 ] && [ "$(grep -c 'CI_HOURS' "$T/bad.err")" = 1 ] \
  && ok "malformed CI_HOURS: one stderr line, expires after 48 h wall time" || bad "malformed: state=$(st_r bad/repo 25) err=$(cat "$T/bad.err")"

# PR 26: new on-period (Tuesday) reruns never-started once again without consuming real rerun
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
setpr_repo acme/app 26 OPEN $SHA "$ns_one"
PR_WATCH_NOW=$MON_0905 bash "$PW" add 26 -R acme/app --then merge >/dev/null 2>&1
PR_WATCH_NOW=$MON_0905 tick
PR_WATCH_NOW=$MON_0910 tick
PR_WATCH_NOW=$TUE_0905 tick
[ "$(lines reruns)" = 2 ] && [ "$(jq -r .reruns "$T/state/acme_app-26.json")" = 0 ] \
  && ok "new on-period (Tue): reruns never-started once again, reruns still 0" || bad "next period: $(cat "$FAKE/reruns" 2>&1) count=$(jq -r .reruns "$T/state/acme_app-26.json")"

# PR 27: GitHub refuses the rerun once: the next tick of the same period tries again
rm -f "$FAKE/notify" "$FAKE/reruns" "$T/state/"*.json
setpr_repo acme/app 27 OPEN $SHA "$ns_one"
PR_WATCH_NOW=$MON_0905 bash "$PW" add 27 -R acme/app --then merge >/dev/null 2>&1
: >"$FAKE/rerun-fail"; PR_WATCH_NOW=$MON_0905 tick; rm -f "$FAKE/rerun-fail"
PR_WATCH_NOW=$MON_0910 tick
[ "$(lines reruns)" = 1 ] && [ "$(st_r acme/app 27)" = pending ] && ok "a refused rerun is tried again on the next tick" || bad "refused rerun: $(cat "$T/out")"

# T-279: a failed run replaced by a newer run counts as green only when every `gh pr checks` row of that check is pass or skipping
rm -f "$FAKE/notify" "$FAKE/reruns" "$FAKE/automerge" "$T/state/"*.json
repl='[{"__typename":"CheckRun","name":"scope","workflowName":"ci","status":"COMPLETED","conclusion":"FAILURE","startedAt":"2026-12-22T04:10:30Z","detailsUrl":"https://github.com/a/b/actions/runs/301/job/1"},{"__typename":"CheckRun","name":"scope","workflowName":"ci","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-22T04:17:27Z","detailsUrl":"https://github.com/a/b/actions/runs/302/job/1"}]'
for n in 41 42 43 44; do setpr_repo plain/repo $n OPEN $SHA "$repl"; bash "$PW" add $n -R plain/repo --then merge >/dev/null 2>&1; done
echo '[{"name":"scope","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-41.json"
echo '[{"name":"scope","workflow":"ci","event":"push","bucket":"fail"},{"name":"scope","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-42.json"
echo '[{"name":"other","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-44.json"
echo 1 >"$FAKE/checks-rc"; tick; rm -f "$FAKE/checks-rc"
[ "$(st_r plain/repo 41)" = merged ] && grep -q "^41 " "$FAKE/automerge" && ok "replaced failure, every gh pr checks row passes: green, merged" || bad "replaced ok: $(cat "$T/out")"
[ "$(st_r plain/repo 42)" = pending ] && [ "$(jq -r .reruns "$T/state/plain_repo-42.json")" = 1 ] && ok "failed push run next to a green pull_request run: still red" || bad "replaced push: $(cat "$T/out")"
[ "$(st_r plain/repo 43)" = pending ] && [ "$(jq -r .reruns "$T/state/plain_repo-43.json")" = 1 ] && ok "gh pr checks failing: strict answer, red" || bad "replaced gh fail: $(cat "$T/out")"
[ "$(st_r plain/repo 44)" = pending ] && [ "$(jq -r .reruns "$T/state/plain_repo-44.json")" = 1 ] && ok "no gh pr checks row for the check: strict answer, red" || bad "replaced no row: $(cat "$T/out")"

# T-227: the release verdict is pr-automerge's gate, not a CI check: a waiting or rejected promotion is not rerun or pinged as red.
rm -f "$FAKE/notify" "$FAKE/reruns" "$FAKE/automerge" "$T/state/"*.json
rel='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"SUCCESS","detailsUrl":"https://github.com/a/b/actions/runs/401/job/1"},{"__typename":"StatusContext","context":"routine/release","state":"FAILURE"}]'
setpr_repo plain/repo 90 OPEN $SHA "$rel"; bash "$PW" add 90 -R plain/repo --then promote >/dev/null 2>&1
: >"$FAKE/am-fail"; tick; tick; rm -f "$FAKE/am-fail"
[ "$(st_r plain/repo 90)" = pending ] && [ ! -f "$FAKE/notify" ] && [ ! -f "$FAKE/reruns" ] && grep -q "^90 -R plain/repo" "$FAKE/automerge" \
  && ok "rejected release review: not a red check, pr-automerge decides" || bad "release status: $(cat "$T/out") $(cat "$FAKE/notify" 2>/dev/null)"

unset PR_WATCH_CONF_DIR PR_WATCH_NOW

# --- T-381: green PR refused for its PR body (token-guard "body lacks:")
rm -f "$FAKE/tracker" "$FAKE/notify" "$FAKE/kinds" "$FAKE/requeue-rc" "$FAKE/am-fail" "$FAKE/am-out" "$FAKE/automerge" "$T/state/"*.json
: >"$FAKE/am-fail"
echo "pr-automerge: acme/app#77: green but token-guard: merge refused: PR 77 body lacks: Risk" >"$FAKE/am-out"
setpr 77 OPEN $SHA "$green"; bash "$PW" add 77 -R acme/app --then merge --task T-381 --project agent-setup >/dev/null 2>&1
tick
[ "$(st 77)" = pending ] && [ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && grep -q "^requeue --project agent-setup T-381 --note .*Risk" "$FAKE/tracker" \
  && [ "$(jq -r '.requeued_sha // ""' "$T/state/acme_app-77.json")" = "$SHA" ] \
  && [ "$(lines notify)" = 0 ] \
  && ok "body lacks with task: first tick requeues once with missing section, stays pending, no Telegram" \
  || bad "body lacks tick 1: state=$(st 77) tracker=$(cat "$FAKE/tracker" 2>&1) notify=$(lines notify) out=$(cat "$T/out")"
tick
[ "$(st 77)" = pending ] && [ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && ! grep -q '^note ' "$FAKE/tracker" 2>/dev/null \
  && [ "$(lines notify)" = 0 ] \
  && ok "body lacks with task: second tick on same head does nothing more" \
  || bad "body lacks tick 2: state=$(st 77) tracker=$(cat "$FAKE/tracker" 2>&1) notify=$(lines notify) out=$(cat "$T/out")"
echo "pr-automerge: acme/app#77: green but token-guard: merge refused: PR 77 body lacks: How it was verified" >"$FAKE/am-out"
tick
[ "$(st 77)" = pending ] && [ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && [ "$(lines notify)" = 1 ] && [ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = alert ] \
  && grep -q "How it was verified" "$FAKE/notify" \
  && ok "body lacks with task: changed missing sections after hand-back alerts once without a second requeue" \
  || bad "body lacks changed: state=$(st 77) tracker=$(cat "$FAKE/tracker" 2>&1) notify=$(cat "$FAKE/notify" 2>&1) kinds=$(cat "$FAKE/kinds" 2>&1)"
tick
[ "$(lines notify)" = 1 ] && [ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && ok "body lacks with task: same changed missing sections do not alert again" \
  || bad "body lacks changed repeat: notify=$(lines notify)"
rm -f "$FAKE/am-fail" "$FAKE/am-out"; tick
[ "$(st 77)" = merged ] && [ "$(jq -r .sha "$T/state/acme_app-77.json")" = "$SHA" ] \
  && ok "body lacks with task: merges on next tick after body is complete, no new commit needed" \
  || bad "body lacks merge: state=$(st 77) out=$(cat "$T/out")"

# full token-guard message: strips trailing "Fix it ..." instructions and keeps all missing sections
rm -f "$FAKE/tracker" "$FAKE/notify" "$T/state/"*.json
: >"$FAKE/am-fail"
echo "pr-automerge: acme/app#78: green but token-guard: merge refused: PR 78 body lacks: What changed; Risk. Fix it with gh pr edit --body-file <file> first. Format: task-contract.md step 7." >"$FAKE/am-out"
setpr 78 OPEN $SHA "$green"; bash "$PW" add 78 -R acme/app --then merge --task T-382 --project agent-setup >/dev/null 2>&1
tick
grep -q "What changed; Risk" "$FAKE/tracker" && ! grep -q "Fix it with gh pr edit" "$FAKE/tracker" \
  && ok "body lacks: keeps all missing sections, strips trailing Fix it text" \
  || bad "body lacks trim: $(cat "$FAKE/tracker" 2>&1)"

# refused requeue (exit 2, e.g. claim still in lease): note once, retry after HANDBACK_RETRY, still merges once body is complete
rm -f "$FAKE/tracker" "$FAKE/notify" "$T/state/"*.json
echo 2 >"$FAKE/requeue-rc"; : >"$FAKE/am-fail"
echo "pr-automerge: acme/app#80: green but token-guard: merge refused: PR 80 body lacks: Risk" >"$FAKE/am-out"
setpr 80 OPEN $SHA "$green"; bash "$PW" add 80 -R acme/app --then merge --task T-383 --project agent-setup >/dev/null 2>&1
tick
[ "$(st 80)" = pending ] && [ "$(grep -c '^note ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && grep -q '^note --project agent-setup T-383 --label Evidence .*Risk' "$FAKE/tracker" \
  && [ "$(jq -r '.handback_at // 0' "$T/state/acme_app-80.json")" -gt 0 ] \
  && [ -z "$(jq -r '.requeued_sha // ""' "$T/state/acme_app-80.json")" ] \
  && [ "$(lines notify)" = 0 ] \
  && ok "body lacks with refused requeue: note once, retry scheduled, no Telegram" \
  || bad "body lacks refused: $(cat "$FAKE/tracker" 2>&1) state=$(cat "$T/state/acme_app-80.json") out=$(cat "$T/out")"
tick
[ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && [ "$(grep -c '^note ' "$FAKE/tracker" 2>/dev/null)" = 1 ] \
  && ok "body lacks with refused requeue: second tick before retry due does nothing more" \
  || bad "body lacks refused tick 2: $(cat "$FAKE/tracker" 2>&1)"
rm -f "$FAKE/requeue-rc"
PR_WATCH_NOW=$(( $(date +%s) + 4000 )) bash "$PW" tick >"$T/out" 2>&1
[ "$(grep -c '^requeue ' "$FAKE/tracker" 2>/dev/null)" = 2 ] \
  && [ "$(jq -r '.requeued_sha // ""' "$T/state/acme_app-80.json")" = "$SHA" ] \
  && [ "$(jq -r '.handback_at // "none"' "$T/state/acme_app-80.json")" = none ] \
  && ok "body lacks with refused requeue: retried once due and recorded" \
  || bad "body lacks refused retry: $(cat "$FAKE/tracker" 2>&1) state=$(cat "$T/state/acme_app-80.json")"
rm -f "$FAKE/am-fail" "$FAKE/am-out"; tick
[ "$(st 80)" = merged ] && ok "body lacks with refused requeue: merges once body is complete" || bad "body lacks refused merge: $(st 80)"

# without --task: one Telegram alert per head sha, stays pending, merges once body is complete
rm -f "$FAKE/tracker" "$FAKE/notify" "$FAKE/kinds" "$T/state/"*.json
: >"$FAKE/am-fail"
echo "pr-automerge: acme/app#79: green but token-guard: merge refused: PR 79 body lacks: Risk" >"$FAKE/am-out"
setpr 79 OPEN $SHA "$green"; bash "$PW" add 79 -R acme/app --then merge >/dev/null 2>&1
tick
[ "$(st 79)" = pending ] && [ "$(lines notify)" = 1 ] && [ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = alert ] \
  && grep -q "Risk" "$FAKE/notify" && [ ! -f "$FAKE/tracker" ] \
  && ok "body lacks without task: one Telegram alert with missing section, stays pending, tracker untouched" \
  || bad "body lacks no-task tick 1: state=$(st 79) notify=$(cat "$FAKE/notify" 2>&1) kinds=$(cat "$FAKE/kinds" 2>&1) out=$(cat "$T/out")"
tick
[ "$(st 79)" = pending ] && [ "$(lines notify)" = 1 ] \
  && ok "body lacks without task: second tick on same head sends no more Telegram" \
  || bad "body lacks no-task tick 2: notify=$(lines notify) out=$(cat "$T/out")"
setpr 79 OPEN $SHA2 "$green"; tick
[ "$(lines notify)" = 2 ] && [ "$(grep -c '^alert$' "$FAKE/kinds" 2>/dev/null)" = 2 ] \
  && ok "body lacks without task: new head sha sends one Telegram alert for new head" \
  || bad "body lacks no-task new sha: notify=$(lines notify) kinds=$(cat "$FAKE/kinds" 2>&1) out=$(cat "$T/out")"
tick
[ "$(lines notify)" = 2 ] \
  && ok "body lacks without task: second tick on new head sends no more Telegram" \
  || bad "body lacks no-task new sha tick 2: notify=$(lines notify)"
rm -f "$FAKE/am-fail" "$FAKE/am-out"; tick
[ "$(st 79)" = merged ] && [ "$(jq -r .sha "$T/state/acme_app-79.json")" = "$SHA2" ] \
  && ok "body lacks without task: merges on next tick after body is complete" \
  || bad "body lacks no-task merge: state=$(st 79) out=$(cat "$T/out")"

# --- T-336: noted entry with no hand-back retry due uses REST (0 GraphQL points) and skips gh pr checks
rm -f "$FAKE/notify" "$FAKE/reruns" "$FAKE/gh.log" "$T/state/"*.json
setpr 50 OPEN $SHA "$pend"; bash "$PW" add 50 -R acme/app --then merge >/dev/null 2>&1
setpr 50 OPEN $SHA "$repl"; tick; tick
[ "$(st 50)" = noted ] && ok "setup noted PR 50" || bad "PR 50 state=$(st 50)"
: >"$FAKE/gh.log"; tick
grep -q "^api repos/acme/app/pulls/50$" "$FAKE/gh.log" && ok "noted PR without handback retry uses REST" || bad "expected REST call for noted PR: $(cat "$FAKE/gh.log")"
! grep -q "^pr view " "$FAKE/gh.log" && ok "noted PR without handback retry skips gh pr view" || bad "unexpected gh pr view: $(cat "$FAKE/gh.log")"
! grep -q "^pr checks " "$FAKE/gh.log" && ok "noted PR without handback retry skips gh pr checks" || bad "unexpected gh pr checks: $(cat "$FAKE/gh.log")"
setpr 50 OPEN $SHA2 "$pend"; tick
[ "$(st 50)" = pending ] && [ "$(jq -r .sha "$T/state/acme_app-50.json")" = "$SHA2" ] && ok "noted PR head move detected via REST resets to pending" || bad "noted head move: $(cat "$T/state/acme_app-50.json")"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
