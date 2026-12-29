#!/bin/bash
# Runs routines/bin/pr-automerge against a fake gh, token guard and claude-notify on PATH. No network, no tokens.
# Usage: bash routines/tests/test-pr-automerge.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AM="$HERE/../bin/pr-automerge"
T=$(mktemp -d); trap 'rm -rf -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"

# gh: `api repos/<r>` prints $FAKE/squash (1 by default); `pr list` lists $FAKE/prs/<n>.json; `pr view <n>` prints it;
# `pr merge` logs its args to $FAKE/merged.
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
case "$1 $2" in
  "api repos/"*/commits/*/statuses*) echo "statuses" >>"$FAKE/apicalls"; [ ! -f "$FAKE/statuses-fail" ] || exit 1
    cat "$FAKE/statuses.json" 2>/dev/null || echo '[{"id":1,"context":"routine/review","state":"success","description":"review-pr: pass (opus; built by sonnet)","created_at":"2026-12-20T10:00:00Z","creator":{"login":"bot"}}]' ;;
  "api repos/"*/actions/runs*) echo "runs $2" >>"$FAKE/apicalls"; [ ! -f "$FAKE/runs-fail" ] || exit 1
    b=${2#*branch=}; b=${b%%&*}; [ ! -f "$FAKE/runs-fail-$b" ] || exit 1; [ -f "$FAKE/runs-$b.json" ] || { echo '{"workflow_runs":[]}'; exit 0; }
    ev=; case "$2" in *event=*) ev=${2#*event=}; ev=${ev%%&*} ;; esac   # GitHub's own filter on ?event=
    jq --arg ev "$ev" '.workflow_runs |= map(select($ev == "" or (.event // "push") == $ev))' "$FAKE/runs-$b.json" ;;
  "api repos/"*/compare/*) cat "$FAKE/behind" 2>/dev/null || echo 0 ;;
  "api -X") echo "$*" >>"$FAKE/updated"; [ ! -f "$FAKE/update-fail" ] || exit 1 ;;
  "api repos/"*/pulls/*/files*) [ ! -f "$FAKE/files-fail" ] || exit 1
    n=${2#*/pulls/}; n=${n%%/*}; cat "$FAKE/files/$n" 2>/dev/null || echo README.md ;;
  "api repos/"*/issues/*/comments*) [ ! -f "$FAKE/comments-fail" ] || exit 1
    n=${2#*/issues/}; n=${n%%/*}   # no file: review-pr's own comment for the head sha
    if [ -f "$FAKE/comments/$n.json" ]; then jq -c '.[]' "$FAKE/comments/$n.json"
    else echo '{"user":{"login":"bot"},"body":"Review: APPROVE 0123456789abcdef0123456789abcdef01234567\n\nok"}'; fi ;;
  "api repos/"*) cat "$FAKE/squash" 2>/dev/null || echo 1 ;;
  "pr list") ls "$FAKE/prs" | sed 's/\.json$//' | jq -R '{number: tonumber}' | jq -s . ;;
  "pr view") cat "$FAKE/prs/$3.json" ;;
  "pr checks") [ -f "$FAKE/checks-$3.json" ] && { cat "$FAKE/checks-$3.json"; [ ! -f "$FAKE/checks-rc" ] || exit "$(cat "$FAKE/checks-rc")"; } || exit 1 ;;
  "pr merge") shift 2; echo "$*" >>"$FAKE/merged" ;;
  *) echo "fake gh: $*" >&2; exit 2 ;;
esac
EOS
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
printf '%s\n' "$*" >>"$FAKE/tracker"; [ ! -f "$FAKE/tracker-fail" ] || { echo "tracker: no such task" >&2; exit 1; }
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
k=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }
echo "$k" >>"$FAKE/kinds"
printf '%s\n----\n' "$1" >>"$FAKE/notify"; echo "${FAKE_NOTIFY_ANS:-sent}"
EOS
# The guard's body check: refuses a body without "What changed".
cat >"$T/guard.py" <<'EOS'
import sys
if sys.argv[1] == "--check-body" and "What changed" not in sys.stdin.read():
    print(f"token-guard: merge refused: PR {sys.argv[3]} body lacks: What changed."); sys.exit(1)
EOS
chmod +x "$T/bin/"*
cat >"$T/routing.json" <<'EOS'
{"risky_paths": ["payment", "^db/migrations/"],
 "models": {"helium-high": {"harness": "agy", "model": "gemini-helium-high", "family": "helium"}, "opus": {"harness": "claude", "model": "opus", "family": "opus"}, "sonnet": {"harness": "claude", "model": "sonnet", "family": "sonnet"},
            "neon-high": {"harness": "agy", "model": "gemini-4-neon-high", "family": "neon"}, "agy-opus": {"harness": "agy", "model": "claude-opus-5-5-high", "family": "opus"}}}
EOS
mkdir -p "$T/confs"; printf 'TRACKER_REPO=acme/tracker\nCODE_REPO=acme/app\n' >"$T/confs/acme-app.conf"
cat >"$T/policy.json" <<'EOS'
{"repos": {"acme/app": {"bases": ["beta", "main"]}, "acme/ci": {"bases": ["dev"], "status": "local-ci"},
           "acme/web": {"bases": ["dev"], "optional": ["Vercel", "Vercel Preview Comments"]},
           "acme/bad": {"bases": ["dev"], "optional": "Vercel"},
           "acme/auto": {"bases": ["beta", "main"], "promote": "auto"}, "acme/tap": {"bases": ["beta", "main"], "promote": "tap"}}}
EOS

SHA=0123456789abcdef0123456789abcdef01234567
REVIEW='{"__typename":"StatusContext","context":"routine/review","state":"SUCCESS"}'   # T-114: the rollup is the head commit's, so a status on an older sha is not in it
GREEN='[{"__typename":"CheckRun","name":"test","status":"COMPLETED","conclusion":"SUCCESS"},{"__typename":"CheckRun","name":"lint","status":"COMPLETED","conclusion":"SKIPPED"},{"__typename":"StatusContext","context":"routine/review","state":"SUCCESS"}]'
fresh() { FAKE="$T/$1"; export FAKE; mkdir -p "$FAKE/prs"; }
# pr <n> [jq overrides]: writes a green, clean, non-draft feature PR into beta, then applies the overrides
pr() {
  jq -n --argjson n "$1" --arg sha "$SHA" --argjson checks "$GREEN" '{number: $n, title: "feat \($n)", isDraft: false,
    isCrossRepository: false, labels: [], baseRefName: "beta", headRefName: "feat/t\($n)-x", headRefOid: $sha,
    mergeStateStatus: "CLEAN", statusCheckRollup: $checks, body: "## What changed\nx", url: "u"}' | jq "${2:-.}" >"$FAKE/prs/$1.json"
}
run() { # run <AUTOMERGE> [args]: output in $FAKE/out, exit code in $RC
  PATH="$T/bin:$PATH" AUTOMERGE_NO_SUDO=1 AUTOMERGE="$1" AUTOMERGE_POLICY="$T/policy.json" AUTOMERGE_GUARD="$T/guard.py" \
    AUTOMERGE_STATE_DIR="$FAKE/state" AUTOMERGE_UNKNOWN_WAIT=0 AUTOMERGE_ROUTING="$T/routing.json" AUTOMERGE_CONF_DIR="$T/confs" bash "$AM" "${@:2}" >"$FAKE/out" 2>&1; RC=$?
}
merged() { grep -c "^$1 " "$FAKE/merged" 2>/dev/null || echo 0; }

fresh feature; pr 1; run acme/app
[ "$(cat "$FAKE/merged")" = "1 -R acme/app --squash --match-head-commit $SHA" ] && ok "green feature PR squash-merges, head pinned" || bad "feature: $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"
[ ! -f "$FAKE/notify" ] && ok "no per-merge Telegram by default (T-64: folds into routine-weekly)" || bad "notify: $(cat "$FAKE/notify")"
fresh feature; pr 1; PR_AUTOMERGE_NOTIFY=1 run acme/app
grep -q 'acme/app#1 beta <- feat/t1-x: feat 1' "$FAKE/notify" && ok "PR_AUTOMERGE_NOTIFY=1: one Telegram lists the merge" || bad "notify: $(cat "$FAKE/notify" 2>/dev/null)"
[ $RC = 0 ] && ok "exit 0" || bad "exit $RC"

# A CANCELLED run replaced by a later run of the same check does not block; anything else red still does.
fresh superseded; pr 31 '.statusCheckRollup = [{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-02T10:00:00Z"},{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-02T10:05:00Z"},'"$REVIEW"']'; run acme/app
[ "$(cat "$FAKE/merged" 2>/dev/null)" = "31 -R acme/app --squash --match-head-commit $SHA" ] && ok "superseded cancelled run ignored: merged" || bad "superseded cancelled run ignored: merged: $(cat "$FAKE/out")"
fresh newestcancel; pr 32 '.statusCheckRollup = [{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-02T10:00:00Z"},{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-02T10:05:00Z"}]'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "newest run cancelled: not merged" || bad "newest run cancelled: not merged: $(cat "$FAKE/out")"
fresh olderred; pr 33 '.statusCheckRollup = [{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"FAILURE","startedAt":"2026-12-02T10:00:00Z"},{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-02T10:05:00Z"}]'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "an older FAILURE of the same check still blocks" || bad "an older FAILURE of the same check still blocks: $(cat "$FAKE/out")"
# T-279: a failed run replaced by a newer run is ignored only when every `gh pr checks` row of that check is pass or skipping.
RUNS='[{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"FAILURE","startedAt":"2026-12-22T04:10:30Z"},{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-22T04:17:27Z"},'"$REVIEW"']'
fresh replok; pr 41 ".statusCheckRollup = $RUNS"; echo '[{"name":"scope","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-41.json"; run acme/app
[ "$(cat "$FAKE/merged" 2>/dev/null)" = "41 -R acme/app --squash --match-head-commit $SHA" ] && ok "failed run replaced by a green run of the same event: merged" || bad "replaced failure: $(cat "$FAKE/out")"
fresh replpush; pr 42 ".statusCheckRollup = $RUNS"; echo '[{"name":"scope","workflow":"ci","event":"push","bucket":"fail"},{"name":"scope","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-42.json"; echo 1 >"$FAKE/checks-rc"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "failed push run next to a green pull_request run still blocks" || bad "replaced push: $(cat "$FAKE/out")"
fresh replfail; pr 43 ".statusCheckRollup = $RUNS"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "gh pr checks failing keeps the strict answer" || bad "replaced gh fail: $(cat "$FAKE/out")"
fresh replnone; pr 44 ".statusCheckRollup = $RUNS"; echo '[{"name":"other","workflow":"ci","event":"pull_request","bucket":"pass"}]' >"$FAKE/checks-44.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "no gh pr checks row for the check keeps the strict answer" || bad "replaced no row: $(cat "$FAKE/out")"
fresh lonecancel; pr 34 '.statusCheckRollup = [{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-02T10:00:00Z"},{"__typename":"CheckRun","workflowName":"ci","name":"unit","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-02T10:01:00Z"}]'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "a lone cancelled check still blocks" || bad "a lone cancelled check still blocks: $(cat "$FAKE/out")"

fresh nomerge
pr 2 '.isDraft = true'
pr 3 '.statusCheckRollup[0].status = "IN_PROGRESS" | .statusCheckRollup[0].conclusion = null'
pr 4 '.statusCheckRollup[0].conclusion = "FAILURE"'
pr 5 '.statusCheckRollup = []'
pr 6 '.mergeStateStatus = "BEHIND"'; echo 2 >"$FAKE/behind"
pr 7 '.labels = [{"name": "hold"}]'
pr 8 '.baseRefName = "main"'
pr 9 '.baseRefName = "release"'
pr 10 '.isCrossRepository = true'
pr 11 '.statusCheckRollup += [{"__typename":"StatusContext","context":"x","state":"PENDING"}]'
run acme/app:promote
[ ! -f "$FAKE/merged" ] && ok "draft, running, failed, no checks, behind, held, non-promotion into main, unknown base, fork, pending status: none merge" || bad "merged: $(cat "$FAKE/merged")"
for w in "2: draft" "3: checks not all green" "4: checks not all green" "5: checks not all green" "6: head is 2 commit(s) behind beta" \
         "7: held by label" "8: only a chore/promote-\* head" "9: base release is not in the policy" "10: from a fork" "11: checks not all green"; do
  grep -q "acme/app#$w" "$FAKE/out" && ok "says #$w" || bad "missing reason #$w: $(cat "$FAKE/out")"
done
[ "$(cat "$FAKE/updated" 2>/dev/null)" = "api -X PUT repos/acme/app/pulls/6/update-branch -f expected_head_sha=$SHA" ] && ok "T-263: BEHIND PR: GitHub asked to update the branch, once, pinned to the head" || bad "update-branch: $(cat "$FAKE/updated" 2>/dev/null)"
grep -q "acme/app#6: head is 2 commit(s) behind beta: asked GitHub to update" "$FAKE/out" && ok "says it asked for the update" || bad "behind msg: $(cat "$FAKE/out")"
fresh behinddry; echo 1 >"$FAKE/behind"; pr 6; run acme/app --dry-run
[ ! -f "$FAKE/updated" ] && [ ! -f "$FAKE/merged" ] && grep -q "would ask GitHub to update" "$FAKE/out" && ok "--dry-run: no update call" || bad "behind dry: $(cat "$FAKE/out")"
fresh behindfail; echo 1 >"$FAKE/behind"; pr 6; touch "$FAKE/update-fail"; run acme/app 6 -R acme/app
[ ! -f "$FAKE/merged" ] && [ $RC = 1 ] && grep -q "asking GitHub to update the branch failed" "$FAKE/out" && ok "update failure: not merged, says so" || bad "behind fail: $RC $(cat "$FAKE/out")"
fresh behindpromo; echo 1 >"$FAKE/behind"; pr 6 ' .baseRefName = "main" | .headRefName = "chore/promote-x"'; run acme/app:promote
[ ! -f "$FAKE/updated" ] && ok "a promotion PR is never updated" || bad "promo updated"
fresh behindbad; echo 3 >"$FAKE/behind"; pr 6 '.statusCheckRollup[0].conclusion = "FAILURE"'; run acme/app
[ ! -f "$FAKE/updated" ] && ok "behind with red checks: not updated" || bad "updated a red PR"
fresh behindcompare; echo 3 >"$FAKE/behind"; pr 6; run acme/app
[ -f "$FAKE/updated" ] && [ ! -f "$FAKE/merged" ] && ok "T-263: CLEAN but behind (strict=false): updated, not merged" || bad "clean behind: $(cat "$FAKE/out")"
[ ! -f "$FAKE/notify" ] && ok "no Telegram when nothing merged" || bad "notify: $(cat "$FAKE/notify")"

fresh promote; pr 20 '.baseRefName = "main" | .headRefName = "chore/promote-2026-11-30" | .body = ""'
run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "not opted in" "$FAKE/out" && ok "promotion without :promote stays" || bad "no-promote: $(cat "$FAKE/out")"
run acme/app:promote
[ "$(cat "$FAKE/merged")" = "20 -R acme/app --merge --match-head-commit $SHA" ] && ok "promotion with :promote: --merge pinned, no body check" || bad "promote: $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"

fresh sync; pr 21 '.headRefName = "main" | .body = "Automated by sync-beta"'
run acme/app
[ "$(cat "$FAKE/merged")" = "21 -R acme/app --merge --match-head-commit $SHA" ] && ok "main -> beta sync merges with --merge, no body check" || bad "sync: $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"

fresh body; pr 22 '.body = "no sections"'
FAKE_NOTIFY_ANS=logged run acme/app; FAKE_NOTIFY_ANS=logged run acme/app
[ ! -f "$FAKE/merged" ] && ok "body the guard refuses: not merged" || bad "body merged"
[ "$(grep -c 'Auto-merge held acme/app#22' "$FAKE/notify" 2>/dev/null)" = 1 ] && [ "$(cat "$FAKE/kinds" 2>/dev/null)" = log ] \
  && ok "held body logged once per head sha (--kind log, logged accepted)" || bad "body notify: $(cat "$FAKE/notify" 2>/dev/null) kinds=$(cat "$FAKE/kinds" 2>/dev/null)"

fresh status; pr 23 '.baseRefName = "dev"'
run acme/ci
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "required status context missing: not merged" || bad "status missing: $(cat "$FAKE/out")"
pr 23 '.baseRefName = "dev" | .statusCheckRollup += [{"__typename":"StatusContext","context":"local-ci","state":"SUCCESS"}]'
run acme/ci
[ "$(merged 23)" = 1 ] && ok "required status context green: merged" || bad "status ok: $(cat "$FAKE/out")"

fresh nosquash; pr 24; echo 0 >"$FAKE/squash"; run acme/app
[ "$(cat "$FAKE/merged")" = "24 -R acme/app --merge --match-head-commit $SHA" ] && ok "repo without squash merges with --merge" || bad "nosquash: $(cat "$FAKE/merged" 2>/dev/null)"

fresh dry; pr 25; run acme/app --dry-run
[ ! -f "$FAKE/merged" ] && [ ! -d "$FAKE/state" ] && grep -q "would gh pr merge --squash" "$FAKE/out" && ok "--dry-run merges and writes nothing" || bad "dry: $(cat "$FAKE/out")"

fresh unlisted; pr 26; run other/repo
[ ! -f "$FAKE/merged" ] && grep -q "skip other/repo: not in" "$FAKE/out" && ok "repo missing from the policy: skipped" || bad "unlisted: $(cat "$FAKE/out")"

fresh none; run ""
[ $RC = 0 ] && grep -q "no AUTOMERGE repos" "$FAKE/out" && ok "no AUTOMERGE: exit 0, nothing done" || bad "none: $RC $(cat "$FAKE/out")"


# One PR (T-96): `pr-automerge <n> -R <repo>` is a session's merge path; it merges or says what is missing.
fresh one_green; pr 30; pr 31; run "" 30 -R acme/app
[ "$(cat "$FAKE/merged")" = "30 -R acme/app --squash --match-head-commit $SHA" ] && [ $RC = 0 ] && ok "one PR: green merges only that PR, repo need not be in AUTOMERGE" || bad "one green: $RC $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"
fresh one_red; pr 32 '.statusCheckRollup[0].conclusion = "FAILURE"'; run "" 32 -R acme/app
[ ! -f "$FAKE/merged" ] && [ $RC = 1 ] && grep -q "acme/app#32: checks not all green" "$FAKE/out" && ok "one PR: red CI refused, exit 1, says why" || bad "one red: $RC $(cat "$FAKE/out")"
fresh one_body; pr 33 '.body = "x"'; run "" 33 -R acme/app
[ ! -f "$FAKE/merged" ] && [ $RC = 1 ] && grep -q "lacks: What changed" "$FAKE/out" && ok "one PR: bad body refused with the missing section" || bad "one body: $RC $(cat "$FAKE/out")"
fresh one_usage; run "" 34
[ $RC = 64 ] && ok "one PR without -R: usage, exit 64" || bad "usage: $RC"
fresh one_promo; pr 35 '.baseRefName = "main" | .headRefName = "chore/promote-x"'; run "acme/app:promote" 35 -R acme/app
grep -q -- "--merge --match-head-commit" "$FAKE/merged" 2>/dev/null && ok "one PR: :promote from AUTOMERGE still applies" || bad "one promo: $(cat "$FAKE/out")"

fresh one_sha; pr 36; run "" 36 -R acme/app --sha 0123456
[ $RC = 0 ] && [ -f "$FAKE/merged" ] && ok "one PR: --sha matching the head merges" || bad "sha ok: $RC $(cat "$FAKE/out")"
fresh one_moved; pr 37; run "" 37 -R acme/app --sha fffffff
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && grep -q "is not the reviewed fffffff" "$FAKE/out" && ok "one PR: head moved since review: refused" || bad "sha moved: $RC $(cat "$FAKE/out")"

# Founder tap (T-110): AUTOMERGE_FOUNDER_TAP grants :promote only with his tap line in a taps.jsonl this user cannot write.
CID=$(printf '%s' "acme/app#38@$SHA" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10)
taps() { printf '%s\n' "$@" >"$FAKE/taps.jsonl"; chmod 444 "$FAKE/taps.jsonl"; }
# The tap file must belong to another user: a fake stat reports uid 0; with own-taps the real stat answers.
cat >"$T/bin/stat" <<'EOS'
#!/bin/bash
[ -f "$FAKE/own-taps" ] && exec /usr/bin/stat "$@"
echo 0
EOS
chmod +x "$T/bin/stat"
tap_run() { AUTOMERGE_TAPS="$FAKE/taps.jsonl" AUTOMERGE_FOUNDER_TAP="$1" run "" 38 -R acme/app --sha "${2:-$SHA}"; }
promo38() { pr 38 '.baseRefName = "main" | .headRefName = "chore/promote-x" | .body = ""'; }
fresh tap_ok; promo38; taps 'half' "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; tap_run k1
[ "$(cat "$FAKE/merged" 2>/dev/null)" = "38 -R acme/app --merge --match-head-commit $SHA" ] && ok "founder tap: promotion merges without :promote in AUTOMERGE" || bad "tap ok: $RC $(cat "$FAKE/out")"
fresh tap_none; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; tap_run k2
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && grep -q "no founder tap k2" "$FAKE/out" && ok "founder tap: unknown tap id refused" || bad "tap none: $RC $(cat "$FAKE/out")"
fresh tap_hold; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"hold\"}"; tap_run k1
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: a Hold tap does not promote" || bad "tap hold: $RC $(cat "$FAKE/out")"
fresh tap_card; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"0000000000\",\"key\":\"go\"}"; tap_run k1
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: a tap on another card (PR or sha) does not promote" || bad "tap card: $RC $(cat "$FAKE/out")"
fresh tap_short; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; tap_run k1 0123456
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: needs the full sha" || bad "tap short: $RC $(cat "$FAKE/out")"
fresh tap_w; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; chmod 644 "$FAKE/taps.jsonl"; tap_run k1
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: a taps file this user can write proves nothing" || bad "tap writable: $RC $(cat "$FAKE/out")"
fresh tap_mine; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; touch "$FAKE/own-taps"; tap_run k1
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: a read-only taps file this user made itself proves nothing" || bad "tap mine: $RC $(cat "$FAKE/out")"
fresh tap_link; promo38; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; mv "$FAKE/taps.jsonl" "$FAKE/real.jsonl"; ln -s "$FAKE/real.jsonl" "$FAKE/taps.jsonl"; tap_run k1
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "founder tap: a symlinked taps file proves nothing" || bad "tap link: $RC $(cat "$FAKE/out")"
# T-114: a work PR into bases[0] merges only with commit status routine/review = success on its head sha.
fresh norev; pr 40 '.statusCheckRollup |= map(select(.context != "routine/review"))'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "acme/app#40: no review on $SHA" "$FAKE/out" && ok "no review status: skipped with \"no review on <sha>\"" || bad "norev: $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"
fresh revok; pr 41; run acme/app
[ "$(merged 41)" = 1 ] && ok "review status on the head sha: merges" || bad "revok: $(cat "$FAKE/out")"
fresh revold; pr 42 '.statusCheckRollup |= map(select(.context != "routine/review"))'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "no review on $SHA" "$FAKE/out" && ok "review status only on an older sha (not in the head rollup): skipped" || bad "revold: $(cat "$FAKE/out")"
fresh revpend; pr 43 '(.statusCheckRollup[] | select(.context == "routine/review") | .state) = "PENDING"'; run acme/app
[ ! -f "$FAKE/merged" ] && ok "review status pending: not merged" || bad "revpend merged"
fresh revpromo; pr 44 '.baseRefName = "main" | .headRefName = "chore/promote-x" | .statusCheckRollup |= map(select(.context != "routine/review"))'; run acme/app:promote
[ "$(merged 44)" = 1 ] && ok "promotion without review status: merges (exempt)" || bad "revpromo: $(cat "$FAKE/out")"
fresh revsync; pr 45 '.headRefName = "main" | .statusCheckRollup |= map(select(.context != "routine/review"))'; run acme/app
[ "$(merged 45)" = 1 ] && ok "main -> beta sync without review status: merges (exempt)" || bad "revsync: $(cat "$FAKE/out")"
fresh revone; pr 46 '.statusCheckRollup |= map(select(.context != "routine/review"))'; run "" 46 -R acme/app --sha 0123456
[ ! -f "$FAKE/merged" ] && [ $RC = 1 ] && grep -q "no review on $SHA" "$FAKE/out" && ok "one PR (--sha): no review status refused, exit 1" || bad "revone: $RC $(cat "$FAKE/out")"

# T-141: a repo's optional checks (policy `optional`, e.g. a Vercel preview whose git author has no seat) do not block,
# and the UNSTABLE merge state they cause is mergeable when nothing else is red. Every other check is still required.
VERCEL_RED='{"__typename":"StatusContext","context":"Vercel","state":"FAILURE"}'
fresh opt_ok; pr 50 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup += ['"$VERCEL_RED"']'; run acme/web
[ "$(merged 50)" = 1 ] && ok "optional check red, UNSTABLE, rest green: merges" || bad "opt_ok: $(cat "$FAKE/out")"
fresh opt_other; pr 51 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup += ['"$VERCEL_RED"'] | .statusCheckRollup[0].conclusion = "FAILURE"'; run acme/web
[ ! -f "$FAKE/merged" ] && grep -q "acme/web#51: checks not all green" "$FAKE/out" && ok "optional red plus a required check red: refused" || bad "opt_other: $(cat "$FAKE/out")"
fresh opt_only; pr 52 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup = ['"$VERCEL_RED"','"$REVIEW"']'; run acme/web
[ "$(merged 52)" = 1 ] && ok "only optional checks and the review: the review counts as the one green check" || bad "opt_only: $(cat "$FAKE/out")"
fresh opt_none; pr 53 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup = ['"$VERCEL_RED"']'; run acme/web
[ ! -f "$FAKE/merged" ] && grep -q "acme/web#53: checks not all green" "$FAKE/out" && ok "only optional checks, no review: refused" || bad "opt_none: $(cat "$FAKE/out")"
fresh opt_unlisted; pr 54 '.mergeStateStatus = "UNSTABLE" | .statusCheckRollup += ['"$VERCEL_RED"']'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "acme/app#54: merge state UNSTABLE" "$FAKE/out" && ok "repo without optional checks: UNSTABLE still skipped" || bad "opt_unlisted: $(cat "$FAKE/out")"
fresh opt_gitleaks; pr 55 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup += [{"__typename":"CheckRun","name":"gitleaks","status":"COMPLETED","conclusion":"FAILURE"}]'; run acme/web
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "UNSTABLE from a non-optional check (gitleaks): refused" || bad "opt_gitleaks: $(cat "$FAKE/out")"
fresh opt_blocked; pr 56 '.baseRefName = "dev" | .mergeStateStatus = "BLOCKED" | .statusCheckRollup += ['"$VERCEL_RED"']'; run acme/web
[ ! -f "$FAKE/merged" ] && grep -q "merge state BLOCKED" "$FAKE/out" && ok "optional checks never excuse BLOCKED" || bad "opt_blocked: $(cat "$FAKE/out")"
fresh opt_one; pr 57 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup += ['"$VERCEL_RED"']'; run "" 57 -R acme/web --sha 0123456
[ $RC = 0 ] && [ "$(merged 57)" = 1 ] && ok "one PR (session path): optional red merges" || bad "opt_one: $RC $(cat "$FAKE/out")"

fresh opt_malformed; pr 58 '.baseRefName = "dev" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup += ['"$VERCEL_RED"']'; run acme/bad
[ ! -f "$FAKE/merged" ] && grep -q "acme/bad#58: merge state UNSTABLE" "$FAKE/out" && ok "malformed optional (a string, not a list): read as none, UNSTABLE skipped" || bad "opt_malformed: $(cat "$FAKE/out")"

# T-154: the routine conf's PROMOTE (policy `promote`) decides promotions; auto needs no :promote, tap needs a founder tap.
promo() { pr "$1" '.baseRefName = "main" | .headRefName = "chore/promote-x" | .body = ""'; }
fresh pa_auto; promo 60; run acme/auto
[ "$(cat "$FAKE/merged" 2>/dev/null)" = "60 -R acme/auto --merge --match-head-commit $SHA" ] && ok "PROMOTE=auto: green promotion merges without :promote" || bad "pa_auto: $(cat "$FAKE/out")"
fresh pa_auto_one; promo 61; run "" 61 -R acme/auto --sha 0123456
[ $RC = 0 ] && [ "$(merged 61)" = 1 ] && ok "PROMOTE=auto: one PR (session path) merges the promotion" || bad "pa_auto_one: $RC $(cat "$FAKE/out")"
fresh pa_auto_red; pr 62 '.baseRefName = "main" | .headRefName = "chore/promote-x" | .mergeStateStatus = "UNSTABLE" | .statusCheckRollup[0].conclusion = "FAILURE"'; run acme/auto
[ ! -f "$FAKE/merged" ] && ok "PROMOTE=auto: a red promotion stays" || bad "pa_auto_red: $(cat "$FAKE/out")"
fresh pa_tap; promo 63; run acme/tap:promote
[ ! -f "$FAKE/merged" ] && grep -q "not opted in" "$FAKE/out" && ok "PROMOTE=tap: :promote in AUTOMERGE does not merge a promotion" || bad "pa_tap: $(cat "$FAKE/out")"
fresh pa_tap_one; promo 64; run "" 64 -R acme/tap --sha 0123456
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && ok "PROMOTE=tap: one PR without a tap is refused" || bad "pa_tap_one: $RC $(cat "$FAKE/out")"
fresh pa_tap_ok; promo 65; CID=$(printf '%s' "acme/tap#65@$SHA" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10)
taps "{\"tapId\":\"k9\",\"cardId\":\"$CID\",\"key\":\"go\"}"
AUTOMERGE_TAPS="$FAKE/taps.jsonl" AUTOMERGE_FOUNDER_TAP=k9 run "" 65 -R acme/tap --sha "$SHA"
[ $RC = 0 ] && [ "$(merged 65)" = 1 ] && ok "PROMOTE=tap: a verified founder tap merges" || bad "pa_tap_ok: $RC $(cat "$FAKE/out")"
fresh pa_feat; pr 66; run acme/tap
[ "$(merged 66)" = 1 ] && ok "PROMOTE=tap: work PRs into the first base still merge" || bad "pa_feat: $(cat "$FAKE/out")"

# T-259: the review status must be review-pr's own pass (commit statuses API), and not by the builder's own family.
st() { jq -n --arg d "$2" --arg c "${3:-routine/review}" --arg t "${4:-2026-12-20T10:00:00Z}" --argjson i "${5:-1}" '{id: $i, context: $c, state: "success", description: $d, created_at: $t, creator: {login: "bot"}}'; }
fresh hand; pr 70; echo "[$(st x 'looks fine, merged by hand')]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "acme/app#70: review on $SHA was posted by hand; run: review-pr --pr 70 --repo acme/app --task T-NNN --project acme-app --post" "$FAKE/out" \
  && ok "hand-posted success: skipped with the review-pr command" || bad "hand: $(cat "$FAKE/merged" 2>/dev/null) | $(cat "$FAKE/out")"
fresh ownfam; pr 71; echo "[$(st x 'review-pr: pass (sonnet; built by claude/sonnet@x)')]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "by the builder's own family (sonnet)" "$FAKE/out" && ok "reviewer of the builder's own family: refused" || bad "ownfam: $(cat "$FAKE/out")"
fresh agyfam; pr 72; echo "[$(st x 'review-pr: pass (opus; built by agy/gemini-4-neon-high)')]" >"$FAKE/statuses.json"; run acme/app
[ "$(merged 72)" = 1 ] && ok "other family: merges" || bad "agyfam: $(cat "$FAKE/out")"
for by in agy/helium-high@x agy/helium-high@x,claude/sonnet@x; do
fresh gemgem; pr 94; echo "[$(st x "review-pr: pass (gemini-4-neon-high; built by $by)")]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "own family (gemini)" "$FAKE/out" && ok "Gemini reviewed work built by $by: refused (T-304)" || bad "gemgem $by: $(cat "$FAKE/out")"
done
fresh agyopus; pr 73; echo "[$(st x 'review-pr: pass (opus; built by agy/claude-opus-5-5-high)')]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "own family (opus)" "$FAKE/out" && ok "same family on another harness: refused" || bad "agyopus: $(cat "$FAKE/out")"
fresh legacy; pr 74; echo "[$(st x 'review-pr: pass (opus)')]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "does not say who built it" "$FAKE/out" && ok "description without built by: refused" || bad "legacy: $(cat "$FAKE/out")"
fresh forged; pr 92; mkdir -p "$FAKE/comments"; echo '[]' >"$FAKE/comments/92.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "no review-pr comment" "$FAKE/out" && ok "status with the right description but no review comment: refused" || bad "forged: $(cat "$FAKE/out")"
fresh forgedsha; pr 93; mkdir -p "$FAKE/comments"; echo '[{"user":{"login":"bot"},"body":"Review: APPROVE ffffffffffffffffffffffffffffffffffffffff"}]' >"$FAKE/comments/93.json"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "review comment for an older sha: refused" || bad "forgedsha merged"
fresh revfail; pr 75; echo "[$(st x 'review-pr: fail (opus; built by neon)')]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "is not a review-pr pass" "$FAKE/out" && ok "review-pr fail under a green rollup: refused" || bad "revfail: $(cat "$FAKE/out")"
fresh handoverfail; pr 76; echo "[$(st x 'by hand' routine/review 2026-12-20T11:00:00Z 2),$(st x 'review-pr: fail (opus)' routine/review 2026-12-20T10:00:00Z 1)]" >"$FAKE/statuses.json"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "hand success over a review-pr fail: refused" || bad "handoverfail merged"
fresh newestwins; pr 77; echo "[$(st x 'review-pr: fail (opus)' routine/review 2026-12-20T10:00:00Z 1),$(st x 'review-pr: pass (opus; built by sonnet)' routine/review 2026-12-20T11:00:00Z 3)]" >"$FAKE/statuses.json"; run acme/app
[ "$(merged 77)" = 1 ] && ok "newest review-pr status counts (pass after fail): merges" || bad "newestwins: $(cat "$FAKE/out")"
fresh stfail; pr 78; touch "$FAKE/statuses-fail"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "cannot read the commit statuses" "$FAKE/out" && ok "statuses API failure: skipped, never merged" || bad "stfail: $(cat "$FAKE/out")"
fresh stpromo; pr 79 '.baseRefName = "main" | .headRefName = "chore/promote-x"'; touch "$FAKE/statuses-fail"; run acme/app:promote
[ "$(merged 79)" = 1 ] && ok "promotion reads no statuses: exempt" || bad "stpromo: $(cat "$FAKE/out")"

# T-252: a PR on a risky path needs a Probe: block in the review-pr comment of the status poster, or a Verify after deploy: line.
risky() { mkdir -p "$FAKE/files" "$FAKE/comments"; echo "src/payment/charge.py" >"$FAKE/files/$1"; }
cmt() { mkdir -p "$FAKE/comments"; jq -n --arg u "$2" --arg b "$3" '[{user: {login: $u}, body: $b}]' >"$FAKE/comments/$1.json"; }
PROBE=$'Review: APPROVE '"$SHA"$'\n\nProbe: curl -s localhost/health\n```\n{"ok":true}\n```'
fresh rk_none; pr 80; risky 80; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "src/payment/charge.py is a risky path" "$FAKE/out" && ok "risky path, no evidence: refused" || bad "rk_none: $(cat "$FAKE/out")"
fresh rk_probe; pr 81; risky 81; cmt 81 bot "$PROBE"; run acme/app
[ "$(merged 81)" = 1 ] && [ ! -f "$FAKE/tracker" ] && ok "risky path with a Probe: command and output from the status poster: merges, no tracker wait" || bad "rk_probe: $(cat "$FAKE/out")"
fresh rk_indent; pr 82; risky 82; cmt 82 bot $'Review: APPROVE '"$SHA"$'\nProbe: ls\n    a.txt'; run acme/app
[ "$(merged 82)" = 1 ] && ok "Probe: with an indented output excerpt counts" || bad "rk_indent: $(cat "$FAKE/out")"
fresh rk_other; pr 83; risky 83; cmt 83 mallory "$PROBE"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "Probe comment by another account: refused" || bad "rk_other merged"
fresh rk_sha; pr 84; risky 84; cmt 84 bot "${PROBE//$SHA/ffffffffffffffffffffffffffffffffffffffff}"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "Probe comment for another sha: refused" || bad "rk_sha merged"
fresh rk_bare; pr 85; risky 85; cmt 85 bot $'Review: APPROVE '"$SHA"$'\nProbe: ls\n\nall good'; run acme/app
[ ! -f "$FAKE/merged" ] && ok "Probe: line with no output: refused" || bad "rk_bare merged"
fresh rk_changes; pr 86; risky 86; cmt 86 bot "${PROBE/APPROVE/CHANGES}"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "Probe inside a CHANGES comment: refused" || bad "rk_changes merged"
VBODY=$'Closes T-5\n\n## What changed\nx\n\nVerify after deploy: charges table has rows'
vb() { pr "$1" ".body = $(jq -Rn --arg b "$VBODY" '$b')"; }
TOM=$(date -d tomorrow +%F 2>/dev/null || date -v+1d +%F)
fresh rk_verify; vb 87; risky 87; run acme/app
[ "$(merged 87)" = 1 ] && grep -qx "wait T-5 --project acme-app --pr 87 --check Verify after deploy: charges table has rows --from $TOM" "$FAKE/tracker" \
  && ok "risky path with a Verify after deploy: line: merges, tracker wait queued for tomorrow" || bad "rk_verify: $(cat "$FAKE/tracker" 2>/dev/null) | $(cat "$FAKE/out")"
fresh rk_vfail; vb 88; risky 88; touch "$FAKE/tracker-fail"; run acme/app
[ "$(merged 88)" = 1 ] && [ $RC = 0 ] && grep -q "tracker wait failed" "$FAKE/out" && ok "tracker wait failure is printed and the merge stands" || bad "rk_vfail: $RC $(cat "$FAKE/out")"
fresh rk_vnotask; pr 89 '.body = "## What changed\nx\nVerify after deploy: rows"'; risky 89; run acme/app
[ ! -f "$FAKE/merged" ] && ok "Verify line without a Closes|Part of first line: refused" || bad "rk_vnotask merged"
fresh rk_dry; vb 90; risky 90; run acme/app --dry-run
[ ! -f "$FAKE/merged" ] && [ ! -f "$FAKE/tracker" ] && grep -q "would tracker wait T-5 | acme-app" "$FAKE/out" && ok "--dry-run: names the tracker wait, runs nothing" || bad "rk_dry: $(cat "$FAKE/out")"
fresh rk_plain; pr 91; mkdir -p "$FAKE/files"; echo "docs/readme.md" >"$FAKE/files/91"; run acme/app
[ "$(merged 91)" = 1 ] && ok "non-risky PR needs no evidence" || bad "rk_plain: $(cat "$FAKE/out")"
fresh rk_filefail; pr 92; touch "$FAKE/files-fail"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "files API failure: skipped (fail closed)" || bad "rk_filefail merged"

# T-260: a red deploy workflow on the base holds work merges.
runs() { jq -n --argjson r "$1" '{workflow_runs: $r}' >"$FAKE/runs-${2:-beta}.json"; }
RED='{"id":9,"workflow_id":1,"name":"Deploy beta","path":".github/workflows/deploy.yml","conclusion":"failure","html_url":"https://ci/9","created_at":"2026-12-20T10:00:00Z"}'
GRN='{"id":10,"workflow_id":1,"name":"Deploy beta","path":".github/workflows/deploy.yml","conclusion":"success","html_url":"https://ci/10","created_at":"2026-12-20T11:00:00Z"}'
TMO='{"id":11,"workflow_id":1,"name":"Deploy beta","path":".github/workflows/deploy.yml","conclusion":"timed_out","html_url":"https://ci/11","created_at":"2026-12-20T12:00:00Z"}'
CIRED='{"id":12,"workflow_id":2,"name":"CI","path":".github/workflows/ci.yml","conclusion":"failure","created_at":"2026-12-20T12:00:00Z"}'
fresh dr_red; pr 100; pr 101; runs "[$RED]"; run acme/app
[ ! -f "$FAKE/merged" ] && [ "$(grep -c 'base beta deploy is red: Deploy beta https://ci/9' "$FAKE/out")" = 2 ] && ok "red deploy on the base: both work PRs held, reason printed" || bad "dr_red: $(cat "$FAKE/out")"
[ "$(grep -c 'Deploy of acme/app is red' "$FAKE/notify" 2>/dev/null)" = 1 ] && ok "one claude-notify for the workflow, not one per PR" || bad "dr_red notify: $(cat "$FAKE/notify" 2>/dev/null)"
[ "$(grep -c '^runs ' "$FAKE/apicalls")" = 1 ] && ok "runs read once per repo and base" || bad "runs reads: $(cat "$FAKE/apicalls")"
run acme/app
[ "$(grep -c 'Deploy of acme/app is red' "$FAKE/notify")" = 1 ] && ok "still red on the next run: no second notify" || bad "dr_red renotify: $(cat "$FAKE/notify")"
runs "[$RED,$GRN]"; run acme/app
[ "$(merged 100)" = 1 ] && [ ! -e "$FAKE/state/deploy-red-acme_app-Deploy_beta" ] && ok "latest run green: merges, marker reset" || bad "dr_green: $(cat "$FAKE/out") $(ls "$FAKE/state")"
rm -f "$FAKE/merged"; pr 103; runs "[$RED,$GRN,$TMO]"; run acme/app
[ "$(grep -c 'Deploy of acme/app is red' "$FAKE/notify")" = 2 ] && grep -q "103: base beta deploy is red: Deploy beta https://ci/11" "$FAKE/out" && ok "green then red again: timed_out holds and notifies again" || bad "dr_red2: $(cat "$FAKE/notify") $(cat "$FAKE/out")"
# Oplify, 2026-12-28: the push deploy failed, four green PRs were held, and only a new push could have lifted the hold.
for ev in schedule workflow_dispatch; do
  fresh "dr_$ev"; pr 120; runs "[$RED,$(jq -c --arg e "$ev" '.event = $e' <<<"$GRN")]"; run acme/app
  [ "$(merged 120)" = 1 ] && ok "a later green $ev deploy lifts the hold" || bad "dr_$ev: $(cat "$FAKE/out")"
done
fresh dr_sched_red; pr 121; runs "[$GRN,$(jq -c '.event = "schedule"' <<<"$TMO")]"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "a later red scheduled deploy holds" || bad "dr_sched_red merged"
fresh dr_prrun; pr 122; runs "[$RED,$(jq -c '.event = "pull_request"' <<<"$GRN")]"; run acme/app
[ ! -f "$FAKE/merged" ] && ok "a green pull_request run is no deploy: still held" || bad "dr_prrun merged"
fresh dr_label; pr 104 '.labels = [{"name": "fixes-deploy"}]'; runs "[$RED]"; run acme/app
[ "$(merged 104)" = 1 ] && ok "fixes-deploy label merges through a red deploy" || bad "dr_label: $(cat "$FAKE/out")"
fresh dr_wf; pr 105; mkdir -p "$FAKE/files"; printf 'src/a.py\n.github/workflows/deploy.yml\n' >"$FAKE/files/105"; runs "[$RED]"; run acme/app
[ "$(merged 105)" = 1 ] && ok "a PR touching .github/workflows/ merges through a red deploy" || bad "dr_wf: $(cat "$FAKE/out")"
fresh dr_two; pr 106; runs "[$RED,$CIRED]"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "Deploy beta" "$FAKE/out" && ok "red deploy plus a red non-deploy workflow: held for the deploy" || bad "dr_two: $(cat "$FAKE/out")"
fresh dr_ci; pr 107; runs "[$CIRED]"; run acme/app
[ "$(merged 107)" = 1 ] && ok "only a non-deploy workflow red: merges" || bad "dr_ci: $(cat "$FAKE/out")"
fresh dr_each; pr 108
runs "[$RED,$GRN,{\"id\":13,\"workflow_id\":3,\"name\":\"deploy-prod\",\"path\":\".github/workflows/x.yml\",\"conclusion\":\"startup_failure\",\"html_url\":\"https://ci/13\",\"created_at\":\"2026-12-20T09:00:00Z\"}]"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "deploy-prod https://ci/13" "$FAKE/out" && ok "each deploy workflow judged by its own latest run (one green, one red: held)" || bad "dr_each: $(cat "$FAKE/out")"
fresh dr_api; pr 109; touch "$FAKE/runs-fail"; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "cannot read the deploy runs" "$FAKE/out" && ok "runs API failure: skip this tick" || bad "dr_api: $(cat "$FAKE/out")"
fresh dr_promo; pr 110 '.baseRefName = "main" | .headRefName = "chore/promote-x"'; runs "[$RED]" beta; run acme/app:promote
[ ! -f "$FAKE/merged" ] && grep -q "110: beta deploy is red, so its code does not go to main: Deploy beta https://ci/9" "$FAKE/out" && ok "promotion is held while the staging deploy is red (T-373)" || bad "dr_promo: $(cat "$FAKE/out")"
mkdir -p "$FAKE/files"; echo .github/workflows/deploy.yml >"$FAKE/files/110"; run acme/app:promote
[ ! -f "$FAKE/merged" ] && ok "a workflow file in the promotion does not lift that hold" || bad "dr_promo files: $(cat "$FAKE/out")"
runs "[$RED,$GRN]" beta; run acme/app:promote
[ "$(merged 110)" = 1 ] && ok "a green staging re-run lifts it" || bad "dr_promo green: $(cat "$FAKE/out")"
fresh dr_promo_label; pr 115 '.baseRefName = "main" | .headRefName = "chore/promote-x" | .labels = [{"name": "fixes-deploy"}]'; runs "[$RED]" beta; run acme/app:promote
[ "$(merged 115)" = 1 ] && ok "fixes-deploy label on the promotion passes a red staging" || bad "dr_promo_label: $(cat "$FAKE/out")"
fresh dr_promo_api; pr 116 '.baseRefName = "main" | .headRefName = "chore/promote-x"'; touch "$FAKE/runs-fail-beta"; run acme/app:promote
[ ! -f "$FAKE/merged" ] && grep -q "cannot read the deploy runs of beta" "$FAKE/out" && ok "staging runs that cannot be read hold the promotion this tick" || bad "dr_promo_api: $(cat "$FAKE/out")"
CID=$(printf '%s' "acme/app#38@$SHA" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10)
fresh dr_promo_tap; promo38; runs "[$RED]" beta; taps "{\"tapId\":\"k1\",\"cardId\":\"$CID\",\"key\":\"go\"}"; tap_run k1
[ "$(merged 38)" = 1 ] && ok "the founder's tap passes a red staging" || bad "dr_promo_tap: $RC $(cat "$FAKE/out")"
fresh dr_promo2; pr 111 '.baseRefName = "main" | .headRefName = "chore/promote-x"'; runs "[$RED]" main; run acme/app:promote
[ ! -f "$FAKE/merged" ] && grep -q "base main deploy is red" "$FAKE/out" && ok "promotion into a red main is held" || bad "dr_promo2: $(cat "$FAKE/out")"
fresh dr_sync; pr 112 '.headRefName = "main"'; runs "[$RED]"; run acme/app
[ "$(merged 112)" = 1 ] && ok "main -> beta sync is not held" || bad "dr_sync: $(cat "$FAKE/out")"
fresh dr_dry; pr 113; runs "[$RED]"; run acme/app --dry-run
[ ! -f "$FAKE/merged" ] && [ ! -d "$FAKE/state" ] && [ ! -f "$FAKE/kinds" ] && grep -q "would notify (deploy-red-acme_app-Deploy_beta)" "$FAKE/out" && ok "--dry-run: red deploy notifies nothing, writes nothing" || bad "dr_dry: $(cat "$FAKE/out")"
fresh dr_none; pr 114; run acme/app
[ "$(merged 114)" = 1 ] && ok "repo with no deploy workflow merges as before" || bad "dr_none: $(cat "$FAKE/out")"

# T-227: a repo listed in RELEASE_REVIEW promotes only a head that release-verdict approved.
rel_status() { printf '[{"id":5,"context":"routine/release","state":"%s","created_at":"2026-12-26T18:00:00Z","creator":{"login":"bot"}}]\n' "$1" >"$FAKE/statuses.json"; }
rel_comments() { mkdir -p "$FAKE/comments"; jq -n '[$ARGS.positional[] | {user:{login:"bot"}, body:.}]' --args "$@" >"$FAKE/comments/$N.json"; }
relpromo() { fresh "$1"; N=$2; promo "$N"; }
held() { [ ! -f "$FAKE/merged" ] && grep -q "no release review on $SHA" "$FAKE/out"; }
export RELEASE_REVIEW="acme/other acme/app"
relpromo rel_none 120; run acme/app:promote
held && ok "no release verdict: promotion held" || bad "rel_none: $(cat "$FAKE/out")"
relpromo rel_old 121; rel_comments "Release review: APPROVE ffffffffffffffffffffffffffffffffffffffff"; run acme/app:promote
held && ok "a verdict on an older commit does not count" || bad "rel_old: $(cat "$FAKE/out")"
relpromo rel_reject 122; rel_status failure; rel_comments "Release review: REJECT $SHA"; run acme/app:promote
held && ok "rejected head: held" || bad "rel_reject: $(cat "$FAKE/out")"
relpromo rel_ok 123; rel_status success; rel_comments "Release review: APPROVE $SHA

ran it"; run acme/app:promote
[ "$(merged 123)" = 1 ] && ok "approved head: merged" || bad "rel_ok: $(cat "$FAKE/out")"
relpromo rel_bare 124; rel_status success; run acme/app:promote
held && ok "a status with no Release review comment does not count" || bad "rel_bare: $(cat "$FAKE/out")"
relpromo rel_other 125; rel_status success; mkdir -p "$FAKE/comments"; echo "[{\"user\":{\"login\":\"someone\"},\"body\":\"Release review: APPROVE $SHA\"}]" >"$FAKE/comments/125.json"; run acme/app:promote
held && ok "the comment must come from the account that posted the status" || bad "rel_other: $(cat "$FAKE/out")"
relpromo rel_later 126; rel_status success; rel_comments "Release review: APPROVE $SHA" "Release review: REJECT $SHA"; run acme/app:promote
held && ok "a later REJECT comment wins over an older success status" || bad "rel_later: $(cat "$FAKE/out")"
relpromo rel_api 127; touch "$FAKE/statuses-fail"; run acme/app:promote
held && ok "statuses API failure: held" || bad "rel_api: $(cat "$FAKE/out")"
relpromo rel_capi 128; rel_status success; touch "$FAKE/comments-fail"; run acme/app:promote
held && ok "comments API failure: held" || bad "rel_capi: $(cat "$FAKE/out")"
export RELEASE_REVIEW="acme/auto"; relpromo rel_auto2 130; run acme/auto
held && ok "PROMOTE=auto listed repo: held without a verdict" || bad "rel_auto2: $(cat "$FAKE/out")"
export RELEASE_REVIEW="acme/app-two"; relpromo rel_unlisted 131; run acme/app:promote
[ "$(merged 131)" = 1 ] && ok "repo not listed (a longer name is not a match): merges as before" || bad "rel_unlisted: $(cat "$FAKE/out")"
unset RELEASE_REVIEW
relpromo rel_env 132; echo 'RELEASE_REVIEW="acme/app"' >"$FAKE/routines.env"; AUTOMERGE_ENV="$FAKE/routines.env" run acme/app:promote
held && ok "RELEASE_REVIEW is read from routines.env" || bad "rel_env: $(cat "$FAKE/out")"
export RELEASE_REVIEW="acme/app"
fresh rel_work; pr 133; run acme/app
[ "$(merged 133)" = 1 ] && ok "a work PR into the integration branch needs no release verdict" || bad "rel_work: $(cat "$FAKE/out")"
fresh rel_tap; pr 38 '.baseRefName = "main" | .headRefName = "chore/promote-x" | .body = ""'
CID=$(printf '%s' "acme/app#38@$SHA" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10)
printf '{"tapId":"r1","cardId":"%s","key":"go"}\n' "$CID" >"$FAKE/taps.jsonl"; chmod 444 "$FAKE/taps.jsonl"
AUTOMERGE_TAPS="$FAKE/taps.jsonl" AUTOMERGE_FOUNDER_TAP=r1 run "" 38 -R acme/app --sha "$SHA"
[ "$(merged 38)" = 1 ] && ok "a verified founder tap needs no release verdict" || bad "rel_tap: $RC $(cat "$FAKE/out")"
unset RELEASE_REVIEW

# T-371: a merge into a conf's PROD_BRANCH waits when now is outside CI_HOURS or fewer than 90 min remain.
mkdir -p "$T/ci-confs"
printf 'CODE_REPO=acme/prod\nPROD_BRANCH=production\nCI_HOURS="Mon-Fri 09:00-20:00 Asia/Kolkata"\n' >"$T/ci-confs/prod.conf"
printf 'CODE_REPO=acme/noprod\nPROD_BRANCH=production\n' >"$T/ci-confs/noprod.conf"
printf 'CODE_REPO=acme/badci\nPROD_BRANCH=production\nCI_HOURS="Funday 99:00-100:00 Mars/Base"\n' >"$T/ci-confs/badci.conf"
printf 'CODE_REPO=acme/emptyci\nPROD_BRANCH=production\nCI_HOURS="   "\n' >"$T/ci-confs/emptyci.conf"
cat >"$T/ci-policy.json" <<'EOS'
{"repos": {"acme/prod": {"bases": ["beta", "production"]}, "acme/noprod": {"bases": ["beta", "production"]},
           "acme/badci": {"bases": ["beta", "production"]}, "acme/emptyci": {"bases": ["beta", "production"]}}}
EOS
run_ci() {
  PATH="$T/bin:$PATH" AUTOMERGE_NO_SUDO=1 AUTOMERGE="$1" AUTOMERGE_POLICY="$T/ci-policy.json" AUTOMERGE_GUARD="$T/guard.py" \
    AUTOMERGE_STATE_DIR="$FAKE/state" AUTOMERGE_UNKNOWN_WAIT=0 AUTOMERGE_ROUTING="$T/routing.json" AUTOMERGE_CONF_DIR="$T/ci-confs" \
    AUTOMERGE_NOW="$2" bash "$AM" "${@:3}" >"$FAKE/out" 2>"$FAKE/err"; RC=$?
}
promo_prod() { pr "$1" '.baseRefName = "production" | .headRefName = "chore/promote-x" | .body = ""'; }
MON_1920=2026-12-28T13:50:00Z   # Monday 19:20 IST (40 min left)
MON_1831=2026-12-28T13:01:00Z   # Monday 18:31 IST (89 min left)
MON_1830=2026-12-28T13:00:00Z   # Monday 18:30 IST (90 min left)
MON_0930=2026-12-28T04:00:00Z   # Monday 09:30 IST
MON_2100=2026-12-28T15:30:00Z   # Monday 21:00 IST (outside window)
SAT_1200=2026-12-26T06:30:00Z   # Saturday 12:00 IST (weekend)

fresh ci_1920; promo_prod 200; run_ci acme/prod:promote "$MON_1920"
[ ! -f "$FAKE/merged" ] && grep -q "acme/prod#200:" "$FAKE/out" && grep -q "20:00 Asia/Kolkata" "$FAKE/out" \
  && ok "CI_HOURS: promotion at 19:20 IST is skipped and names closing time" || bad "ci_1920: merged=$(cat "$FAKE/merged" 2>/dev/null) out=$(cat "$FAKE/out")"
fresh ci_1920_one; promo_prod 201; run_ci acme/prod:promote "$MON_1920" 201 -R acme/prod --sha 0123456
[ $RC = 1 ] && [ ! -f "$FAKE/merged" ] && grep -q "20:00 Asia/Kolkata" "$FAKE/out" \
  && ok "CI_HOURS: single-PR mode at 19:20 IST exits 1 and names closing time" || bad "ci_1920_one: rc=$RC out=$(cat "$FAKE/out")"
fresh ci_1831; promo_prod 202; run_ci acme/prod:promote "$MON_1831"
[ ! -f "$FAKE/merged" ] && grep -q "20:00 Asia/Kolkata" "$FAKE/out" \
  && ok "CI_HOURS: promotion at 18:31 IST (89 min left) is skipped" || bad "ci_1831: out=$(cat "$FAKE/out")"
fresh ci_1830; promo_prod 203; run_ci acme/prod:promote "$MON_1830"
[ "$(merged 203)" = 1 ] && ok "CI_HOURS: promotion at 18:30 IST (90 min left) merges" || bad "ci_1830: out=$(cat "$FAKE/out")"
fresh ci_0930; promo_prod 204; run_ci acme/prod:promote "$MON_0930"
[ "$(merged 204)" = 1 ] && ok "CI_HOURS: promotion at 09:30 IST merges" || bad "ci_0930: out=$(cat "$FAKE/out")"
fresh ci_2100; promo_prod 205; run_ci acme/prod:promote "$MON_2100"
[ ! -f "$FAKE/merged" ] && grep -q "outside CI_HOURS" "$FAKE/out" \
  && ok "CI_HOURS: promotion at 21:00 IST (outside window) is skipped" || bad "ci_2100: out=$(cat "$FAKE/out")"
fresh ci_sat; promo_prod 206; run_ci acme/prod:promote "$SAT_1200"
[ ! -f "$FAKE/merged" ] && grep -q "outside CI_HOURS" "$FAKE/out" \
  && ok "CI_HOURS: promotion on Saturday is skipped" || bad "ci_sat: out=$(cat "$FAKE/out")"
fresh ci_beta; pr 207; run_ci acme/prod:promote "$MON_1920"
[ "$(merged 207)" = 1 ] && ok "CI_HOURS: PR into beta at 19:20 IST merges as today" || bad "ci_beta: out=$(cat "$FAKE/out")"
fresh ci_none; promo_prod 208; run_ci acme/noprod:promote "$MON_1920"
[ "$(merged 208)" = 1 ] && ok "CI_HOURS: promotion in repo with no CI_HOURS merges as today" || bad "ci_none: out=$(cat "$FAKE/out")"
fresh ci_bad; promo_prod 209; run_ci acme/badci:promote "$MON_1920"
[ "$(merged 209)" = 1 ] && grep -q "CI_HOURS" "$FAKE/err" \
  && ok "CI_HOURS: malformed value warns on stderr and merges as today" || bad "ci_bad: merged=$(cat "$FAKE/merged" 2>/dev/null) err=$(cat "$FAKE/err")"
fresh ci_empty; promo_prod 210; run_ci acme/emptyci:promote "$MON_1920"
[ "$(merged 210)" = 1 ] && [ ! -s "$FAKE/err" ] \
  && ok "CI_HOURS: blank value is silent and merges as today" || bad "ci_empty: merged=$(cat "$FAKE/merged" 2>/dev/null) err=$(cat "$FAKE/err")"
fresh ci_dry; promo_prod 211; run_ci acme/prod:promote "$MON_1920" --dry-run
[ ! -f "$FAKE/merged" ] && grep -q "20:00 Asia/Kolkata" "$FAKE/out" && ! grep -q "would gh pr merge" "$FAKE/out" \
  && ok "CI_HOURS: --dry-run prints the skip line instead of would merge" || bad "ci_dry: out=$(cat "$FAKE/out")"

echo; [ $fails = 0 ] && echo "test-pr-automerge: all passed" || { echo "test-pr-automerge: $fails failed"; exit 1; }
