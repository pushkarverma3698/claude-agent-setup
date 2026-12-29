#!/bin/bash
# Tests routines/bin/failure-classes with a fake tracker. No network.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); FC="$HERE/../bin/failure-classes"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
cat >"$T/tracker" <<'X'
#!/bin/bash
echo "$*" >>"$CALLS"; [ "$1" = add ] && echo "added T-900"; exit 0
X
chmod +x "$T/tracker"
export CALLS="$T/calls" FAILURE_TRACKER="$T/tracker" FAILURE_STATE="$T/st.json" FAILURE_NOW=$(date -u -d 2026-12-07T12:00:00 +%s)
fail=0; ok() { echo "ok  $1"; }; no() { echo "FAIL $1"; fail=1; }
cls() { printf '%s\n' "$1" | python3 "$FC" --classify | cut -f1; }
for p in "probe|2026-12-01T01:00:00+0000 vps claude-routine[1]: main skipped: probe said signed in? no account answered" \
         "apify-token|2026-12-01T01:00:00 founderos-jobs failed:unknown: Job sweep failed: Apify token invalid" \
         "commitlint|commitlint: subject may not be empty" \
         "ci-billing|2026-12-01T01:00:00 x failed:billing: recent account payments have failed" \
         "gh-quota|API rate limit exceeded for user" \
         "guard-deny:token-guard|BLOCKED by token-guard: foreground CI watch" \
         "ci-red:promotion-gate|CI red: Promotion gate on beta" \
         "auth-expired|2026-12-01T01:00:00 bh failed:auth: signed out" \
         "ignored|2026-12-01T01:00:00 bh failed:limit: usage limit" \
         "auth-expired|2026-12-12T09:03:29 agent-setup blocked:needs-you: Login reached its time limit" \
         "auth-expired|2026-12-12T19:43:29 agent-setup blocked:login: login required — run /login · Login reached its time limit" \
         "ignored|2026-12-11T09:26:59 bh-client blocked:needs-you: 14 PRs stuck on Vercel check; refund text needed" \
         "ignored|2026-12-12T17:16:38 pr-review blocked:approval: PR #166 UNSTABLE; waiting on your decision" \
         "run-git|2026-12-12T02:45:13 supervisor failed:git: routine-worktree: mirror fetch failed: error: fetching ref" \
         "run-stalled|2026-12-13T17:04:08 agent-setup failed:stalled: Showing related cards T-122 and T-116" \
         "org-disabled|2026-12-15T01:07:04 account-check failed:unknown: Your organization has disabled Claude subscription access for Claude Code" \
         "org-disabled|2026-12-15T02:43:35 founderos-jobs blocked:login: org disabled OAuth — use API key or ask admin · Your organization has disabled Claude subscription access for Claude Code" \
         "org-disabled|2026-12-22T05:15:00 account-check failed:auth: Your organization has disabled Claude subscription access for Claude Code" \
         "org-disabled|2026-12-22T05:15:00 agent-setup blocked:login: org disabled Claude subscription access" \
         "run-start|2026-12-09T00:13:22 agent-setup failed:start: " \
         "ignored|2026-12-14T01:00:00 bh blocked:needs-you: is login required on checkout?" \
         "ignored|2026-12-14T01:00:00 bh blocked:needs-you: main promotion PR blocked by guard; PR #1401 needs your review" \
         "ignored|2026-12-14T01:00:00 bh blocked:limit: hit the weekly limit" \
         "run-oom|2026-12-09T13:13:42 bh-morning failed:oom: PR #238 review findings sent" \
         "ignored|2026-12-16T01:00:00 agent-setup blocked:github: email_unverified" \
         "ignored|2026-12-16T01:00:00 bh blocked:needs-you: should /login redirect to the dashboard after signup?" \
         "ignored|2026-12-16T01:00:00 bh blocked:approval: user login expired page copy needs your sign-off" \
         "ignored|2026-12-15T16:31:54 founderos-app blocked:approval: FounderOS MCP beta install needs sudo decision; 5 tasks waiting" \
         "ignored|2026-12-17T16:30:49 founderos-app blocked:approval: beta install needs sudo access answer; nothing built" \
         "ignored|2026-12-16T16:30:38 founderos-app blocked:approval: FounderOS beta install needs sudo or a manual run" \
         "ignored|2026-12-18T16:30:38 founderos-app blocked:approval: T-12 blocked; nothing ready to build, sudo question open" \
         "ignored|2026-12-18T16:30:38 bh blocked:approval: approve the billing screen copy" \
         "ignored|2026-12-18T16:30:38 bh blocked:needs-you: what should the billing screen show for past due invoices?" \
         "ci-billing|2026-12-19T03:19:00 bh-client blocked:billing: bh-client org billing blocks CI; needs access" \
         "ignored|2026-12-16T09:26:39 founderos-jobs blocked:access: Apify prod token rejected since 15 Dec; no work shipped" \
         "ignored|2026-12-19T03:20:29 founderos-jobs blocked:access: Apify job-search token rejected; needs new token and restart" \
         "ignored|2026-12-23T10:36:20 oplify-admin blocked:waiting: waits on T-4: add the production server secrets" \
         "apify-token|2026-12-19T03:20:29 founderos-jobs failed:unknown: Apify job-search token rejected" \
         "access|2026-12-19T03:21:00 supervisor blocked:access: needs sudo to restart founderos" \
         "access|2026-12-15T14:50:12 supervisor blocked:access: T-651 needs AWS credentials; none found in config files" \
         "run-error|2026-12-16T01:00:00 bh-morning failed:error: e2e GET /login returned 500" \
         "run-error|2026-12-16T01:00:00 bh-morning failed:error: tests hit the limit of 3 retries" \
         "ignored|2026-12-16T01:00:00 bh blocked:limit: hit your session limit" \
         "org-disabled|2026-12-16T09:25:41+00:00 host claude-routine[1]: skip alt2: login expired or invalid, run /login for this account (Your organization has disabled Claude subscription access for Claude Code)" \
         "run-planner|2026-12-25T06:19:12 founderos-jobs failed:planner: build-task exited 5: back to the planner: diff_too_large: 1201 changed lines exceeds 800, log /home/claude-agent/work/FounderOS/.git/worktrees/feat-t129-cloudflare-turnstile-12-rows-7d-probe-to/gate-r" \
         "run-died|2026-12-25T17:45:55 founderos-jobs failed:died: build-task exited 2: tracker: git merge origin/feat/t129-cloudflare-turnstile-12-rows-7d-probe-to in /home/claude-agent/work/FounderOS/.claude/worktrees/feat-t129-cloudflare-turnstile-12-rows-7d-probe" \
         "run-error|2026-12-25T17:45:55 founderos-jobs failed:error: exception in src/probe.py" \
         "run-error|2026-12-25T17:45:55 founderos-jobs failed:error: probe.ts threw" \
         "run-error|2026-12-25T17:45:55 founderos-jobs failed:error: failed to read feat/t129-probe/data" \
         "run-error|2026-12-25T17:45:55 founderos-jobs failed:error: reprobe failed" \
         "run-error|2026-12-25T17:45:55 founderos-jobs failed:error: my_probe failed" \
         "probe|2026-12-25T17:45:55 founderos-jobs failed:unknown: probe failed" \
         "probe|2026-12-25T17:45:55 founderos-jobs failed:unknown: probe: no answer" \
         "probe|2026-12-25T17:45:55 founderos-jobs failed:unknown: account probe." \
         "unclassified|something odd happened"; do
  want=${p%%|*}; got=$(cls "${p#*|}"); [ "$got" = "$want" ] && ok "class $want" || no "class $want, got $got"
done
l() { printf '2026-12-0%sT0%s:00:00 founderos-jobs failed:unknown: Job sweep failed: Apify token invalid\n' "$1" "$1"; }
l 1 | python3 "$FC" >/dev/null; [ ! -s "$CALLS" ] && ok "1st: no card" || no "1st filed"
l 2 | python3 "$FC" >/dev/null; [ "$(grep -c '^add' "$CALLS")" = 1 ] && grep -q "P1" "$CALLS" && ok "2nd: one P1 card" || no "2nd: $(cat "$CALLS")"
l 2 | python3 "$FC" >/dev/null; [ "$(grep -cE "^(add|note)" "$CALLS")" = 1 ] && ok "same line again: ignored" || no "dup counted"
l 3 | python3 "$FC" >/dev/null; [ "$(grep -c '^add' "$CALLS")" = 1 ] && grep -q '^note --project agent-setup T-900 repeat 2026-12-03: 3 in 7 d' "$CALLS" && ok "3rd: note, no new card" || no "3rd: $(cat "$CALLS")"
grep '^note .*T-900 repeat' "$CALLS" | grep -q -- '--quiet$' && ok "repeat note is quiet: the card is not re-queued (T-304)" || no "loud repeat note: $(cat "$CALLS")"
{ l 4; l 5; } | python3 "$FC" >/dev/null; [ "$(grep -c '^set .*P0' "$CALLS")" = 1 ] && ok "5th: P0 once" || no "5th: $(cat "$CALLS")"
l 6 | python3 "$FC" >/dev/null; [ "$(grep -c '^set' "$CALLS")" = 1 ] && ok "6th: no 2nd P0 set" || no "6th"
: >"$CALLS"; printf '2026-11-20T01:00:00 x commitlint failed\n2026-12-07T01:00:00 x commitlint failed\n' | python3 "$FC" >/dev/null
[ ! -s "$CALLS" ] && ok "repeats 17 days apart: no card" || no "old repeat filed"
printf '2026-12-07T02:00:00 x commitlint failed\n' | FAILURE_TRACKER=false python3 "$FC" >/dev/null 2>&1; r=$?
printf '2026-12-07T02:00:00 x commitlint failed\n' | python3 "$FC" >/dev/null
[ $r = 1 ] && grep -q '^add' "$CALLS" && ok "tracker failure: exit 1, retried next time" || no "retry r=$r $(cat "$CALLS")"
# T-357: a kind (run-*, unclassified, friction-*) names no cause, so any number of its events makes no tracker call; --counts shows them
: >"$CALLS"; rm -f "$T/st.json"
kinds() { local h; for h in 1 2 3 4 5 6 7; do
  printf '2026-12-07T0%s:00:00 agent-setup friction:guard: token-guard refused sed (%s)\n' $h $h
  printf '2026-12-07T0%s:00:00 founderos-jobs failed:planner: build-task exited 5 (%s)\n' $h $h
  printf '2026-12-07T0%s:00:00 something odd (%s)\n' $h $h; done; }
[ "$(cls "$(kinds | head -1)")" = friction-guard ] && ok "class friction-guard" || no "friction class"
kinds | python3 "$FC" >/dev/null; r=$?
[ $r = 0 ] && [ ! -s "$CALLS" ] && ok "7 events of each kind: no tracker call" || no "kinds r=$r: $(cut -c1-120 "$CALLS")"
python3 - "$T/st.json" <<'P'
import json,sys
st=json.load(open(sys.argv[1]))
for c in st["classes"].values(): c.update(task="T-900", p0=False)
json.dump(st,open(sys.argv[1],"w"))
P
printf '2026-12-07T08:00:00 founderos-jobs failed:planner: build-task exited 5 (8)\n' | python3 "$FC" >/dev/null
[ ! -s "$CALLS" ] && ok "a kind's old card gets no note and no new priority" || no "old kind card: $(cut -c1-120 "$CALLS")"
printf '2026-11-25T01:00:00 bh failed:git: too old\n2026-12-07T01:00:00 x commitlint failed\n' | python3 "$FC" >/dev/null
cp "$T/st.json" "$T/st.before"; python3 "$FC" --counts </dev/null >"$T/out"; r=$?
[ $r = 0 ] && [ "$(head -1 "$T/out")" = "run-planner: 8 in 7 d" ] && grep -qx 'friction-guard@agent-setup: 7 in 7 d' "$T/out" && grep -qx 'unclassified: 7 in 7 d' "$T/out" \
  && ok "--counts: each kind's 7-day count, most first" || no "--counts r=$r $(cat "$T/out")"
[ "$(sed -n 2,4p "$T/out" | grep -o '([0-9])' | tr -d '\n')" = "(6)(7)(8)" ] && ok "--counts: the 3 newest lines under each kind" || no "--counts lines: $(cat "$T/out")"
! grep -q 'commitlint\|run-git' "$T/out" && ok "--counts: no named cause, nothing older than 7 days" || no "--counts extra: $(cat "$T/out")"
cmp -s "$T/st.json" "$T/st.before" && [ ! -s "$CALLS" ] && ok "--counts changes nothing" || no "--counts wrote"
# a card filed before DONE_WHEN has no `dw` in the state: its next repeat adds one corrected Done when note, once
c() { printf '2026-12-0%sT0%s:00:00 founderos-jobs commitlint: subject may not be empty (%s)\n' "$1" "$1" "$1"; }
: >"$CALLS"; rm -f "$T/st.json"; { c 1; c 2; } | python3 "$FC" >/dev/null
grep -q '^2\. That file is changed .* a test fails on the old file' "$CALLS" && ok "card: numbered, buildable Done when" || no "Done when: $(cat "$CALLS")"
: >"$CALLS"; python3 - "$T/st.json" <<'P'
import json,sys
st=json.load(open(sys.argv[1]))
for c in st["classes"].values(): c.pop("dw", None)
json.dump(st,open(sys.argv[1],"w"))
P
{ c 3; c 4; } | python3 "$FC" >/dev/null
[ "$(grep -c -- '--label Done when' "$CALLS")" = 1 ] && ok "old card: one corrected Done when note" || no "old card dw: $(cat "$CALLS")"
# the tracker takes one class's card for another's (exit 5): this file already counts per class, so it files anyway; its own old card is noted
cat >"$T/tracker" <<'X'
#!/bin/bash
echo "$*" >>"$CALLS"; [ "$1" = add ] || exit 0
case " $* " in *" --not-duplicate-of T-269 "*) echo "added T-901"; exit 0;; esac
echo "tracker: possible duplicate of T-269 ($DUP_TITLE; similar title). Add to it instead:" >&2; exit 5
X
export DUP_TITLE="Repeated run failure: gh-quota"; : >"$CALLS"; rm -f "$T/st.json"
{ c 1; c 2; } | python3 "$FC" >"$T/out" 2>&1; r=$?; c 3 | python3 "$FC" >/dev/null
[ $r = 0 ] && grep -q 'filed T-901' "$T/out" && grep -q '^note .*T-901 repeat' "$CALLS" && ok "another class's card is not a duplicate: own card filed" || no "not-duplicate r=$r $(cat "$T/out" "$CALLS")"
export DUP_TITLE="Repeated run failure: commitlint"; : >"$CALLS"; rm -f "$T/st.json"
{ c 1; c 2; } | python3 "$FC" >"$T/out" 2>&1; r=$?
[ $r = 0 ] && [ "$(grep -c '^add' "$CALLS")" = 1 ] && grep -q '^note .*T-269 repeat' "$CALLS" && ok "its own open card: noted, no second one" || no "own card r=$r $(cat "$T/out" "$CALLS")"
# T-327: every card failure-classes files passes `task-doc card --lead` with no planner edit
TD="$HERE/../bin/task-doc"; REPO="$HERE/../.."
mkdir -p "$T/conf"; printf "GATE='bash routines/tests/run-changed.sh'\n" >"$T/conf/agent-setup.conf"
cat >"$T/card-tracker" <<'X'
#!/usr/bin/env python3
import json, os, sys
p = os.environ["CARD_JSON"]
if sys.argv[1] == "add":
    notes = sys.argv[sys.argv.index("--notes") + 1]
    title = sys.argv[-1]
    json.dump({"task": "T-900", "title": title, "status": "Not started",
               "columns": [["Risk", "normal"], ["Acceptance criteria", notes]]}, open(p, "w"))
    print("added T-900")
elif sys.argv[1] == "show":
    sys.stdout.write(open(p).read())
X
chmod +x "$T/card-tracker"
check_lead_card() {
  local label="$1" lines="$2" want_in="${3:-}"
  rm -f "$T/st.json" "$T/card.json"
  printf '%s\n' "$lines" | CARD_JSON="$T/card.json" FAILURE_TRACKER="$T/card-tracker" python3 "$FC" >/dev/null
  [ -s "$T/card.json" ] || { no "task-doc --lead ($label): no card filed"; return; }
  out=$(CARD_JSON="$T/card.json" TRACKER_BIN="$T/card-tracker" PR_INTAKE_CONF_DIR="$T/conf" \
        python3 "$TD" card T-900 --lead --project agent-setup --repo "$REPO" 2>&1)
  r=$?
  if [ $r != 0 ]; then
    no "task-doc --lead ($label) exited $r: $out"
  elif [ -n "$want_in" ] && ! grep -qF -- "$want_in" <<<"$out"; then
    no "task-doc --lead ($label): missing '$want_in'"
  else
    ok "task-doc --lead ($label): exit 0"
  fi
}
check_lead_card "unmapped run failure" \
  $'2026-12-01T01:00:00 founderos-jobs failed:unknown: Apify token invalid (a)\n2026-12-02T01:00:00 founderos-jobs failed:unknown: Apify token invalid (b)' \
  "Apify token invalid"
check_lead_card "guard-deny:token-guard maps to its hook" \
  $'2026-12-01T01:00:00 BLOCKED by token-guard: foreground CI watch (a)\n2026-12-02T01:00:00 BLOCKED by token-guard: foreground CI watch (b)' \
  "- \`claude-remote-hooks/token-guard.py\`"
# T-141: a second identical blocked:access ask (or another line for the same open card) adds no card and no repeat note
cat >"$T/tracker" <<'X'
#!/bin/bash
echo "$*" >>"$CALLS"; [ "$1" = add ] && echo "added T-902"; exit 0
X
chmod +x "$T/tracker"
: >"$CALLS"; rm -f "$T/st.json"
printf '%s\n' \
  '2026-12-01T08:35:59 oplify-admin blocked:access: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets' \
  '2026-12-02T17:02:00 oplify-admin blocked:access: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets' \
  | python3 "$FC" >/dev/null
[ ! -s "$CALLS" ] && ok "T-141: second identical access ask files no card" || no "T-141 dup identical: $(cat "$CALLS")"
printf '%s\n' \
  '2026-12-03T10:00:00 bh-client blocked:access: add Vercel team access' \
  | python3 "$FC" >/dev/null
[ "$(grep -c '^add' "$CALLS")" = 1 ] && ok "T-141: second distinct access ask files one card" || no "T-141 distinct: $(cat "$CALLS")"
printf '%s\n' \
  '2026-12-04T10:00:00 oplify-admin blocked:access: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets' \
  | python3 "$FC" >/dev/null
[ "$(grep -c '^note' "$CALLS")" = 0 ] && ok "T-141: repeat of first identical access ask adds no note" || no "T-141 repeat note: $(cat "$CALLS")"
printf '%s\n' \
  '2026-12-05T10:00:00 founderos-app blocked:access: provide server sudo access (T-12) so install passes' \
  '2026-12-06T10:00:00 founderos-app blocked:access: public test install still stuck on T-12 sudo grant' \
  | python3 "$FC" >/dev/null
[ "$(grep -c '^note' "$CALLS")" = 1 ] && ok "T-141: same card ID (T-12) adds at most one note" || no "T-141 same card: $(cat "$CALLS")"
printf '%s\n' \
  '2026-12-07T09:00:00 oplify-admin blocked:waiting: waits on T-4: add production server secrets' \
  | python3 "$FC" >/dev/null
[ "$(grep -c '^note' "$CALLS")" = 1 ] && ok "T-141: blocked:waiting adds no repeat note" || no "T-141 waiting note: $(cat "$CALLS")"
exit $fail
