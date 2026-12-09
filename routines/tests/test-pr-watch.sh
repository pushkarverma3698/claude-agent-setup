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
case "$1 $2" in
  "pr view") f="$FAKE/pr-$3.json"; [ -f "$f" ] || exit 1
    if [[ "$*" == *--jq* ]]; then jq -r .headRefOid "$f"; else cat "$f"; fi ;;
  "run rerun") echo "$3 $*" >>"$FAKE/reruns" ;;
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
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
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
[ "$(lines notify)" = 1 ] && ok "second red: one ping" || bad "pings: $(lines notify)"
tick; tick; [ "$(lines notify)" = 1 ] && [ "$(lines reruns)" = 1 ] && ok "noted entry: no more pings or reruns" || bad "noted entry acted again"

# --- red without a task: ping only
rm -f "$FAKE/tracker"; setpr 5 OPEN $SHA "$pend"; bash "$PW" add 5 -R acme/app --then merge >/dev/null 2>&1
setpr 5 OPEN $SHA "$red"; tick; tick
[ "$(st 5)" = noted ] && [ ! -f "$FAKE/tracker" ] && ok "no task: pinged, tracker untouched" || bad "no-task red: state $(st 5) $(cat "$T/out")"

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

# --- concurrent ticks: the second one backs off while the first holds the lock
if command -v flock >/dev/null 2>&1; then
  ( exec 9>"$T/state/.lock"; flock -n 9 || exit 1; sleep 1 ) & sleep 0.3
  bash "$PW" tick >"$T/out3" 2>&1; wait
  grep -q "another tick is running" "$T/out3" && ok "a tick backs off while another holds the lock" || bad "no flock: $(cat "$T/out3")"
else echo "skip flock test (no flock here)"; fi

# --- rm
bash "$PW" rm 3 -R acme/app >/dev/null 2>&1; bash "$PW" has 3 -R acme/app && bad "rm left the entry" || ok "rm removes an entry"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
