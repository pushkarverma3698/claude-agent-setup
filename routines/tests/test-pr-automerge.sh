#!/bin/bash
# Runs routines/bin/pr-automerge against a fake gh, token guard and claude-notify on PATH. No network, no tokens.
# Usage: bash routines/tests/test-pr-automerge.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AM="$HERE/../bin/pr-automerge"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"

# gh: `api repos/<r>` prints $FAKE/squash (1 by default); `pr list` lists $FAKE/prs/<n>.json; `pr view <n>` prints it;
# `pr merge` logs its args to $FAKE/merged.
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
case "$1 $2" in
  "api repos/"*) cat "$FAKE/squash" 2>/dev/null || echo 1 ;;
  "pr list") ls "$FAKE/prs" | sed 's/\.json$//' | jq -R '{number: tonumber}' | jq -s . ;;
  "pr view") cat "$FAKE/prs/$3.json" ;;
  "pr merge") shift 2; echo "$*" >>"$FAKE/merged" ;;
  *) echo "fake gh: $*" >&2; exit 2 ;;
esac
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
    AUTOMERGE_STATE_DIR="$FAKE/state" AUTOMERGE_UNKNOWN_WAIT=0 bash "$AM" "${@:2}" >"$FAKE/out" 2>&1; RC=$?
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
fresh lonecancel; pr 34 '.statusCheckRollup = [{"__typename":"CheckRun","workflowName":"ci","name":"scope","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2026-12-02T10:00:00Z"},{"__typename":"CheckRun","workflowName":"ci","name":"unit","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"2026-12-02T10:01:00Z"}]'; run acme/app
[ ! -f "$FAKE/merged" ] && grep -q "checks not all green" "$FAKE/out" && ok "a lone cancelled check still blocks" || bad "a lone cancelled check still blocks: $(cat "$FAKE/out")"

fresh nomerge
pr 2 '.isDraft = true'
pr 3 '.statusCheckRollup[0].status = "IN_PROGRESS" | .statusCheckRollup[0].conclusion = null'
pr 4 '.statusCheckRollup[0].conclusion = "FAILURE"'
pr 5 '.statusCheckRollup = []'
pr 6 '.mergeStateStatus = "BEHIND"'
pr 7 '.labels = [{"name": "hold"}]'
pr 8 '.baseRefName = "main"'
pr 9 '.baseRefName = "release"'
pr 10 '.isCrossRepository = true'
pr 11 '.statusCheckRollup += [{"__typename":"StatusContext","context":"x","state":"PENDING"}]'
run acme/app:promote
[ ! -f "$FAKE/merged" ] && ok "draft, running, failed, no checks, behind, held, non-promotion into main, unknown base, fork, pending status: none merge" || bad "merged: $(cat "$FAKE/merged")"
for w in "2: draft" "3: checks not all green" "4: checks not all green" "5: checks not all green" "6: merge state BEHIND" \
         "7: held by label" "8: only a chore/promote-\* head" "9: base release is not in the policy" "10: from a fork" "11: checks not all green"; do
  grep -q "acme/app#$w" "$FAKE/out" && ok "says #$w" || bad "missing reason #$w: $(cat "$FAKE/out")"
done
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

echo; [ $fails = 0 ] && echo "test-pr-automerge: all passed" || { echo "test-pr-automerge: $fails failed"; exit 1; }
