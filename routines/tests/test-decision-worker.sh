#!/bin/bash
# Runs routines/bin/decision-worker against a fake gh, pr-automerge and claude-notify. No network, no tokens.
# Covers T-110: a ready promotion PR becomes ONE card, a tap merges through pr-automerge with the card's sha, once.
# Usage: bash routines/tests/test-decision-worker.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DW="$HERE/../bin/decision-worker"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin" "$T/state" "$T/conf"
export FAKE="$T/fake" DW_DIR="$T/state" DW_CONF_DIR="$T/conf" DW_AUTOMERGE="$T/bin/pr-automerge" DW_DEPLOY_WAIT=0 PATH="$T/bin:$PATH"
mkdir -p "$FAKE"

# gh: `pr list -R r` prints the PRs in $FAKE/<r with / as _>/*.json; `pr view <n> -R r` one of them;
# `run list --commit <sha>` prints $FAKE/runs.json.
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/gh.log"
d="$FAKE/$(for a in "$@"; do [ "$p" = -R ] && echo "${a//\//_}"; p=$a; done)"
case "$1 $2" in
  "pr list") [ -f "$FAKE/list-fails" ] && exit 1; [ -d "$d" ] || { echo '[]'; exit 0; }; jq -s . "$d"/*.json ;;
  "pr view") [ -f "$FAKE/view-fails" ] && exit 1
             [ -f "$FAKE/merge-view-fails" ] && [ "${*: -1}" = mergeCommit ] && exit 1; cat "$d/$3.json" ;;
  "run list") cat "$FAKE/runs.json" 2>/dev/null || echo '[]' ;;
  api\ repos/*/pulls*)
    [ -f "$FAKE/list-fails" ] && exit 1
    repo=$(sed -E 's#^repos/([^/]+/[^/]+)/pulls.*#\1#' <<<"$2")
    base=$(sed -nE 's/.*[?&]base=([^&]+).*/\1/p' <<<"$2")
    rd="$FAKE/${repo//\//_}"
    [ -d "$rd" ] || { echo '[]'; exit 0; }
    jq -s --arg b "$base" '[.[] | select($b == "" or .baseRefName == $b) | {number, base: {ref: .baseRefName}, head: {ref: .headRefName, sha: .headRefOid}}]' "$rd"/*.json ;;
  *) echo "fake gh: $*" >&2; exit 2 ;;
esac
EOS
cat >"$T/bin/pr-automerge" <<'EOS'
#!/bin/bash
echo "tap=${AUTOMERGE_FOUNDER_TAP:-} $*" >>"$FAKE/automerge"
[ -f "$FAKE/am-out" ] && cat "$FAKE/am-out"
[ -f "$FAKE/am-fail" ] && exit 1; exit 0
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
k=none
if [ "${1:-}" = --kind ]; then k=$2; shift 2; fi
echo "$k" >>"$FAKE/kinds"
printf '%s\n----\n' "$1" >>"$FAKE/notify"; echo sent
EOS
chmod +x "$T/bin/"*

printf 'CODE_REPO=acme/api\nBASE=beta\nPROD_BRANCH=production\nPROMOTE=tap\n' >"$T/conf/api.conf"
printf 'CODE_REPO=acme/web\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\n' >"$T/conf/web.conf"
printf 'CODE_REPO=acme/solo\nBASE=main\nPROD_BRANCH=main\nPROMOTE=tap\n' >"$T/conf/solo.conf"
printf 'REPO=nothing-here\n' >"$T/conf/old.conf"

SHA=0123456789abcdef0123456789abcdef01234567
SHA2=fedcba9876543210fedcba9876543210fedcba98
MERGE=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
green='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"SUCCESS"},{"__typename":"CheckRun","name":"e2e-staging","workflowName":"ci","status":"COMPLETED","conclusion":"SUCCESS"}]'
red='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"FAILURE"}]'
pend='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"IN_PROGRESS","conclusion":""}]'
# pr <repo> <n> <base> <head> <sha> <rollup> [jq overrides]
pr() {
  mkdir -p "$FAKE/${1//\//_}"
  jq -n --argjson n "$2" --arg base "$3" --arg head "$4" --arg sha "$5" --argjson r "$6" --arg m "$MERGE" '{
    number:$n, state:"OPEN", title:"Promote \($base)", url:"https://github.com/x/pull/\($n)", isDraft:false, labels:[],
    baseRefName:$base, headRefName:$head, headRefOid:$sha, mergeStateStatus:"CLEAN", statusCheckRollup:$r, mergeCommit:{oid:$m},
    body:"## What changed\nstuff\n## NOT VERIFIED\n- NOT VERIFIED: push notifications on a real phone\n- NOT VERIFIED - the Razorpay webhook\nChecked first: x",
    commits:[{messageHeadline:"Merge pull request #11 from x/feat/a", messageBody:"feat: add the invoice export"},
             {messageHeadline:"fix: stop double charge (#12)", messageBody:""},
             {messageHeadline:"wip", messageBody:""}]}' | jq "${7:-.}" >"$FAKE/${1//\//_}/$2.json"
}
clear() { rm -rf "$FAKE"; mkdir -p "$FAKE"; rm -rf "$T/state"; mkdir -p "$T/state"; }
tick() { bash "$DW" tick >"$T/out" 2>&1; }
ncards() { jq '.cards | length' "$T/state/cards.json" 2>/dev/null || echo "-"; }
lines() { [ -f "$FAKE/$1" ] || { echo 0; return; }; grep -c . "$FAKE/$1"; }
idof() { printf '%s' "$1" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10; }

# --- 1. ready + green -> one card, all the parts the founder needs
clear; pr acme/api 7 production chore/promote-2026-12-09 $SHA "$green"
tick
[ "$(ncards)" = 1 ] && ok "ready+green promotion: one card" || bad "cards: $(ncards) $(cat "$T/out")"
C=$(jq -r '.cards[0]' "$T/state/cards.json" 2>/dev/null)
ID=$(idof "acme/api#7@$SHA")
[ "$(jq -r .id <<<"$C")" = "$ID" ] && ok "card id = first 10 hex of sha256(repo#n@sha)" || bad "id: $(jq -r .id <<<"$C") want $ID"
[ "$(jq -c '[.buttons[]|.key]' <<<"$C")" = '["go","hold"]' ] && ok "buttons: go, hold" || bad "buttons: $(jq -c .buttons <<<"$C")"
[ "$(jq -c '[.buttons[]|.label]' <<<"$C")" = '["Promote to prod","Hold"]' ] && ok "button labels" || bad "labels: $(jq -c .buttons <<<"$C")"
Q=$(jq -r .question <<<"$C")
for want in "acme/api" "the invoice export" "stop double charge" "2 of 2" "e2e-staging" "push notifications on a real phone" "Razorpay webhook" "https://github.com/x/pull/7"; do
  grep -qF -- "$want" <<<"$Q" && ok "question has: $want" || bad "question lacks '$want': $Q"
done
grep -q "## NOT VERIFIED" <<<"$Q" && bad "a NOT VERIFIED heading is listed as an item" || ok "NOT VERIFIED headings are left out"
grep -q "wip" <<<"$Q" && bad "a commit that is not a merged PR is listed" || ok "only merged PRs are listed"
[ "$(jq -r .project <<<"$C")" = promote ] && [ "$(jq -r .read "$T/state/cards.json")" = true ] && ok "project promote, read=true" || bad "project/read"
tick; [ "$(ncards)" = 1 ] && [ "$(jq -r '.cards[0].id' "$T/state/cards.json")" = "$ID" ] && ok "second tick: same single card" || bad "second tick changed cards"
[ "$(lines notify)" = 0 ] && ok "a tap repo sends no extra Telegram" || bad "notify on tap repo: $(cat "$FAKE/notify")"

# --- 2. not ready -> no card
for case in draft red pending behind label feature nonpromo; do
  clear
  case $case in
    draft)  pr acme/api 7 production chore/promote-x $SHA "$green" '.isDraft = true' ;;
    red)    pr acme/api 7 production chore/promote-x $SHA "$red" ;;
    pending) pr acme/api 7 production chore/promote-x $SHA "$pend" ;;
    behind) pr acme/api 7 production chore/promote-x $SHA "$green" '.mergeStateStatus = "BEHIND"' ;;
    label)  pr acme/api 7 production chore/promote-x $SHA "$green" '.labels = [{"name":"hold"}]' ;;
    feature) pr acme/api 7 production feat/t5-thing $SHA "$green" ;;
    nonpromo) pr acme/api 7 beta chore/promote-x $SHA "$green" ;;
  esac
  tick; [ "$(ncards)" = 0 ] && ok "no card: $case" || bad "card for $case: $(ncards)"
done
clear; pr acme/api 7 production beta $SHA "$green"; tick
[ "$(ncards)" = 0 ] && ok "head == BASE: no card (pr-automerge promotes only chore/promote-*)" || bad "head==BASE: $(ncards)"
clear; pr acme/solo 3 main chore/promote-x $SHA "$green"; tick
[ "$(ncards)" = 0 ] && ok "BASE == PROD_BRANCH: no promotion step" || bad "solo repo got a card"
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; touch "$FAKE/list-fails"; tick
[ "$(jq -r .read "$T/state/cards.json")" = false ] && ok "a repo that could not be read sets read=false (no card is closed for it)" || bad "read flag: $(cat "$T/state/cards.json")"

# --- 3. PROMOTE=auto -> one info line, no card, no button
clear; pr acme/web 4 main chore/promote-x $SHA "$green"; tick
[ "$(ncards)" = 0 ] && ok "auto repo: no card" || bad "auto repo card"
[ "$(lines notify)" = 2 ] && grep -q "acme/web" "$FAKE/notify" && grep -q "merges itself" "$FAKE/notify" && ok "auto repo: one info Telegram" || bad "auto notify: $(cat "$FAKE/notify" 2>/dev/null)"
[ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = log ] && ok "auto repo uses --kind log" || bad "auto kind: $(cat "$FAKE/kinds" 2>/dev/null)"
tick; [ "$(grep -c '^----$' "$FAKE/notify")" = 1 ] && ok "auto repo: not repeated for the same head" || bad "auto info repeated"
pr acme/web 4 main chore/promote-x $SHA2 "$green"; tick
[ "$(grep -c '^----$' "$FAKE/notify")" = 2 ] && ok "auto repo: a new head gets a new info line" || bad "auto new head"

# --- 4. tap go -> pr-automerge with the card's sha, once, even when asked twice
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
echo '[{"workflowName":"deploy","status":"completed","conclusion":"success","event":"push","url":"https://github.com/x/actions/runs/9"}]' >"$FAKE/runs.json"
R=$(bash "$DW" tap tap1 "$ID" go)
[ "$(lines automerge)" = 1 ] && grep -q "^tap=tap1 7 -R acme/api --sha $SHA\$" "$FAKE/automerge" && ok "go: pr-automerge 7 -R acme/api --sha <card sha>, tap id passed for pr-automerge to check" || bad "automerge call: $(cat "$FAKE/automerge" 2>/dev/null)"
[ "$(jq -r .ok <<<"$R")" = true ] && grep -qi "live" <<<"$R" && grep -q "0123456" <<<"$R" && ok "go: result says merged and live, with the sha" || bad "go result: $R"
R2=$(bash "$DW" tap tap1 "$ID" go)
[ "$(lines automerge)" = 1 ] && [ "$R" = "$R2" ] && ok "same tap id twice: merged once, same answer" || bad "tap repeated: $(lines automerge) / $R2"

# --- 5. head moved after the card -> refused, new card for the new head
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
pr acme/api 7 production chore/promote-x $SHA2 "$green"
R=$(bash "$DW" tap tap2 "$ID" go)
[ "$(lines automerge)" = 0 ] && [ "$(jq -r .ok <<<"$R")" = false ] && grep -qi "new commit" <<<"$R" && ok "moved head: refused, nothing merged" || bad "moved head: $R / $(cat "$FAKE/automerge" 2>/dev/null)"
[ "$(jq -r '.cards[0].id' "$T/state/cards.json")" = "$(idof "acme/api#7@$SHA2")" ] && ok "moved head: the card is re-posted under the new head" || bad "new card: $(jq -c '.cards' "$T/state/cards.json")"

# --- 6. hold -> no merge, no card for that sha, a new head brings it back
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
R=$(bash "$DW" tap tap3 "$ID" hold)
[ "$(lines automerge)" = 0 ] && [ "$(jq -r .ok <<<"$R")" = true ] && grep -qi "hold" <<<"$R" && ok "hold: nothing merged, ok answer" || bad "hold: $R"
tick; [ "$(ncards)" = 0 ] && ok "hold: remembered for that sha (no card)" || bad "held card came back"
pr acme/api 7 production chore/promote-x $SHA2 "$green"; tick
[ "$(ncards)" = 1 ] && ok "hold: a new head asks again" || bad "new head after hold: $(ncards)"

# --- 7. merge refused by pr-automerge, deploy not yet known, deploy failed
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
echo "pr-automerge: acme/api#7: merge state BLOCKED" >"$FAKE/am-out"; touch "$FAKE/am-fail"
R=$(bash "$DW" tap t4 "$ID" go)
[ "$(jq -r .ok <<<"$R")" = false ] && grep -q "merge state BLOCKED" <<<"$R" && ok "pr-automerge refusal is passed on in words" || bad "refusal: $R"
rm "$FAKE/am-fail" "$FAKE/am-out"; echo '[]' >"$FAKE/runs.json"
R=$(bash "$DW" tap t5 "$ID" go)
[ "$(jq -r .ok <<<"$R")" = true ] && grep -qi "deploy not confirmed" <<<"$R" && ok "merged, no deploy run seen yet: says so" || bad "unconfirmed: $R"
echo '[{"workflowName":"deploy","status":"in_progress","conclusion":"","event":"push","url":"u"}]' >"$FAKE/runs.json"; : >"$FAKE/notify"
bash "$DW" tick >/dev/null 2>&1; [ "$(lines notify)" = 0 ] && ok "deploy still running: no message yet" || bad "early notify"
echo '[{"workflowName":"deploy","status":"completed","conclusion":"success","event":"push","url":"https://github.com/x/actions/runs/9"}]' >"$FAKE/runs.json"
bash "$DW" tick >/dev/null 2>&1; grep -q "live" "$FAKE/notify" && grep -q "acme/api" "$FAKE/notify" && ok "deploy finished later: one Telegram, live" || bad "live notify: $(cat "$FAKE/notify")"
[ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = log ] && ok "live deploy uses --kind log" || bad "live kind: $(cat "$FAKE/kinds" 2>/dev/null)"
: >"$FAKE/notify"; bash "$DW" tick >/dev/null 2>&1; [ "$(lines notify)" = 0 ] && ok "the deploy is reported once" || bad "deploy reported twice"
# failed deploy discovered on tick -> --kind alert
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
echo '[]' >"$FAKE/runs.json"; bash "$DW" tap t5f "$ID" go >/dev/null
echo '[{"workflowName":"deploy","status":"completed","conclusion":"failure","event":"push","url":"https://github.com/x/actions/runs/9"}]' >"$FAKE/runs.json"
: >"$FAKE/notify"; : >"$FAKE/kinds"; bash "$DW" tick >/dev/null 2>&1
grep -q "Deploy failed" "$FAKE/notify" && [ "$(tail -1 "$FAKE/kinds" 2>/dev/null)" = alert ] && ok "failed deploy on tick uses --kind alert" || bad "failed deploy kind: $(cat "$FAKE/kinds" 2>/dev/null) / $(cat "$FAKE/notify" 2>/dev/null)"
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
echo '[{"workflowName":"deploy","status":"completed","conclusion":"failure","event":"push","url":"https://github.com/x/actions/runs/9"}]' >"$FAKE/runs.json"
R=$(bash "$DW" tap t6 "$ID" go)
grep -qi "deploy failed" <<<"$R" && ok "failed deploy: result says failed with the run" || bad "failed deploy: $R"

# --- 7b. merged, but GitHub does not give the merge commit: no follow-up is promised that never comes
clear; pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA"); touch "$FAKE/merge-view-fails"
R=$(bash "$DW" tap t6b "$ID" go); rm -f "$FAKE/merge-view-fails"
[ "$(jq -r .ok <<<"$R")" = true ] && grep -q "gh run list -R acme/api" <<<"$R" && ! grep -qi "one more message" <<<"$R" \
  && ok "merge commit unknown: says how to check the deploy, promises no message" || bad "merge commit unknown: $R"

# --- 8. unknown card, typed answer, unreadable PR
clear
R=$(bash "$DW" tap t7 0000000000 go); [ "$(jq -r .ok <<<"$R")" = false ] && ok "unknown card id: refused" || bad "unknown card: $R"
pr acme/api 7 production chore/promote-x $SHA "$green"; tick; ID=$(idof "acme/api#7@$SHA")
bash "$DW" tap t8 "$ID" bogus >"$T/o" 2>&1; [ "$(jq -r .ok "$T/o")" = false ] && [ "$(lines automerge)" = 0 ] && ok "unknown button: refused, nothing merged" || bad "bogus key: $(cat "$T/o")"
touch "$FAKE/view-fails"; bash "$DW" tap t9 "$ID" go >"$T/o" 2>&1; rc=$?
[ $rc -ne 0 ] && [ "$(lines automerge)" = 0 ] && ok "GitHub unreachable: non-zero exit so the bridge retries, nothing merged" || bad "unreadable PR rc=$rc $(cat "$T/o")"

# --- 9. T-336: list reads use REST (0 GraphQL points) and skip pr view when held or already notified
clear; pr acme/api 7 production feat/t5-thing $SHA "$green"
tick
grep -q "^api repos/acme/api/pulls?" "$FAKE/gh.log" && ok "build_cards lists open PRs via REST" || bad "expected REST pulls list: $(cat "$FAKE/gh.log")"
! grep -q "^pr list " "$FAKE/gh.log" && ok "build_cards does not call GraphQL pr list" || bad "unexpected gh pr list: $(cat "$FAKE/gh.log")"
! grep -q "^pr view " "$FAKE/gh.log" && ok "no promotion PR: skips gh pr view" || bad "unexpected gh pr view: $(cat "$FAKE/gh.log")"
clear; pr acme/api 7 production chore/promote-x $SHA "$green"
tick; ID=$(idof "acme/api#7@$SHA")
bash "$DW" tap t10 "$ID" hold >/dev/null
: >"$FAKE/gh.log"; tick
! grep -q "^pr view " "$FAKE/gh.log" && ok "held promotion PR: skips gh pr view" || bad "held PR called gh pr view: $(cat "$FAKE/gh.log")"
clear; pr acme/web 4 main chore/promote-x $SHA "$green"
tick; : >"$FAKE/gh.log"; tick
! grep -q "^pr view " "$FAKE/gh.log" && ok "already-notified auto promotion PR: skips gh pr view" || bad "notified auto PR called gh pr view: $(cat "$FAKE/gh.log")"

echo; [ $fails = 0 ] && echo "all decision-worker tests passed" || { echo "$fails failed"; exit 1; }
