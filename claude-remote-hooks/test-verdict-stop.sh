#!/bin/bash
# Run: ./test-verdict-stop.sh   (no network, no tokens). Exit 0 = all cases pass.
H="$(dirname "$0")/verdict-stop.py"; T=$(mktemp -d); trap 'rm -r "$T"' EXIT
fail=0
unset AGENT_ROLE   # a reviewer runs with it set, and the hook then allows every stop
export CRED_ROOT="$T/cfg"   # T-154: saved founder credentials; empty unless a case writes one
user() { printf '{"type":"user","message":{"content":%s}}\n' "$(jq -Rn --arg c "$1" '$c')"; }
result() { echo '{"type":"user","message":{"content":[{"type":"tool_result","content":"ok"}]}}'; }
tool() { printf '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"%s","input":%s}]}}\n' "$1" "$2"; }
say() { printf '{"type":"assistant","message":{"content":[{"type":"text","text":%s}]}}\n' "$(jq -Rn --arg c "$1" '$c')"; }
run() { # run <block|pass> <final message> <label>; the transcript is on stdin
  cat >"$T/t.jsonl"
  jq -n --arg t "$T/t.jsonl" --arg m "$2" --argjson a "${ACTIVE:-false}" --arg c "${CWD:-/tmp}" \
    '{hook_event_name:"Stop",transcript_path:$t,last_assistant_message:$m,stop_hook_active:$a,cwd:$c}' >"$T/in.json"
  python3 "$H" <"$T/in.json" >/dev/null 2>"$T/err"; rc=$?
  case "$1" in
    block) [ $rc -eq 2 ] && grep -q 'Verdict: YES' "$T/err" ;;
    ask) [ $rc -eq 2 ] && grep -q 'Decide it and carry on, or name the class' "$T/err" ;;
    refuse) [ $rc -eq 2 ] && grep -qE 'Handoff refused|handoff line must|Cannot tell which repo' "$T/err" ;;
    pass) [ $rc -eq 0 ] && [ ! -s "$T/err" ] ;;
    creds) [ $rc -eq 2 ] && grep -q 'Saved founder credentials exist' "$T/err" ;;
  # run sits at the end of a pipe (a subshell), so a variable set here would be lost: leave a file
  esac && echo "ok   $1  $3" || { echo "FAIL $1  $3 (rc=$rc)"; : >"$T/failed"; }
}
edit() { user "fix it"; tool Edit '{"file_path":"a"}'; result; }

edit | run block "All done, tests pass." "edited, no verdict"
{ user "ship"; tool Bash '{"command":"git -C /x push origin b"}'; result; } | run block "Pushed." "git -C push, no verdict"
{ user "ship"; tool Bash '{"command":"gh pr create --base beta"}'; result; } | run block "Opened." "PR, no verdict"
edit | run block "Verdict: maybe" "not a verdict value"
edit | run block "Verdict: NO: CI is red" "NO without a check command"
edit | run block "I will write Verdict: YES next" "verdict not on its own line"
edit | run pass "Fixed.
Verdict: YES" "edited, YES"
edit | run pass "Blocked.
**Verdict: NO: staging is down, checked with curl -I staging**
Outstanding from your end: none" "bold NO with a check, then the closing section"
ACTIVE=true edit | ACTIVE=true run pass "still none" "stop_hook_active: one block only, never a loop"
{ user "what does it do?"; tool Read '{"file_path":"a"}'; result; } | run pass "It does X." "read-only turn"
{ user "status?"; tool Bash '{"command":"git status"}'; result; } | run pass "Clean." "read-only Bash"
{ user "why"; } | run pass "Because." "no tools"
{ edit; say "Fixed. Verdict: YES"; user "and what is left?"; tool Read '{"file_path":"a"}'; result; } | run pass "Nothing." "an edit in an earlier turn does not count"
{ user "x"; tool Edit '{"file_path":"a"}'; result; printf '{"type":"assistant","isSidechain":true,"message":{"content":[{"type":"text","text":"x"}]}}\n'; } | run block "Done." "sidechain rows do not end the turn"
{ user "x"; echo 'not json'; tool Edit '{"file_path":"a"}'; result; } | run block "Done." "a corrupt row is skipped"

# closing questions (T-85): decide and carry on, or name one of the 5 classes
q() { user "go"; tool Read '{"file_path":"a"}'; result; }
q | run ask "Two ways to do it:
1. Keep the cron.
2. Move to a timer.
Which do you prefer?" "option menu"
q | run ask "The fix is ready. Want me to open the PR?" "offer as a question"
q | run ask "1. Keep it.
2. Remove it.
Tell me which one and I will start." "menu with no question mark"
q | run ask "Done. If you want, I can add a warning too." "offer with no question mark"
q | run ask "Which one: yes to all three, or not now? Default is yes." "question then a short tail on the same line"
q | run ask "**Should I merge it?**" "bold question"
q | run ask "Should I send the PR to review?" "the word send in a sentence names no class"
q | run ask "Who is the buyer?
My pick is founders.
The other option is small shops." "question just above the closing lines"
q | run pass "money: the VPS upsize costs 6 EUR a month. Should I order it?" "money: named"
q | run pass "needs access: Vercel token. Can you add it?" "needs access: named"
q | run pass "**Irreversible:** this drops 105 volumes. Delete them?" "bold irreversible: named"
q | run pass "Draft is ready.
1. send: reply to the customer from your inbox, yes or no?" "send: named in a numbered line"
q | run pass "personal fact: your joining date at the last job?" "personal fact: named"
q | run pass "Fixed the timer and ran it once." "no question"
q | run pass "Why did it fail? The token had expired.
I replaced the lookup.
Ran it twice.
Both runs passed." "a question early in the message is not the closing"
q | run pass 'The log filter is `grep "ok?"` and the URL is https://x.test/a?b=1 now.' "question marks in code and URLs"
q | run pass 'A reply ending in "Yes?" means the new code is live.' "a quoted question"
q | run pass 'Run this:
```
echo "Should I?"
```' "a question inside a code block"
q | run pass "**Is the manual testing done?** No. Two cases are left." "his own question, restated and answered"
ACTIVE=true q | ACTIVE=true run pass "Which one?" "one block only"
{ edit; } | run ask "Pushed. Should I merge?
Verdict: YES" "question above the verdict line"
{ edit; } | run block "Pushed. Should I merge?" "work turn with a question and no verdict gets both reasons"
{ edit; } | run ask "Pushed. Should I merge?" "...including the question reason"
wrap() { q; tool mcp__ccd_turn__wrap_up "$1"; result; }
wrap '{"recap":"Built.","ask":"Build T-16 here next?"}' | run ask "Built it." "app next-step box asks a question"
wrap '{"recap":"Built.","ask":"money: order the bigger VPS?"}' | run pass "Built it." "app question names a class"
wrap '{"recap":"Built."}' | run pass "Built it." "app recap with no question"

# T-112: `Verdict: YES (handed to pr-watch #n)` counts only while `pr-watch has` finds the entry; fails closed
cat >"$T/pw-has" <<'EOS'
#!/bin/bash
[ "$1 $2 $3 $4" = "has 12 -R acme/app" ]
EOS
cat >"$T/pw-slow" <<'EOS'
#!/bin/bash
sleep 30
EOS
chmod +x "$T/pw-has" "$T/pw-slow"
export VERDICT_PR_WATCH="$T/pw-has"
edit | run pass "Waiting on CI.
Verdict: YES (handed to pr-watch #12 -R acme/app)" "handoff, entry exists (-R form)"
edit | run pass "Verdict: YES (handed to pr-watch acme/app#12)" "handoff, entry exists (owner/repo#n form)"
edit | run refuse "Verdict: YES (handed to pr-watch #13 -R acme/app)" "handoff, no entry for that PR"
edit | run refuse "Verdict: YES (handed to pr-watch)" "handoff line without a PR number"
edit | run refuse "Verdict: YES (handed to pr-watch #12)" "handoff with no repo and no origin remote to read"
{ edit; } | run pass "Mentioning pr-watch in prose.
Verdict: YES" "plain YES is untouched"
edit | VERDICT_PR_WATCH=/nonexistent/pw run refuse "Verdict: YES (handed to pr-watch #12 -R acme/app)" "check cannot run: fails closed"
t0=$(date +%s)
edit | VERDICT_PR_WATCH="$T/pw-slow" run refuse "Verdict: YES (handed to pr-watch #12 -R acme/app)" "check times out: fails closed"
[ $(( $(date +%s) - t0 )) -le 12 ] && echo "ok   pass  timeout is short" || { echo "FAIL timeout is long"; fail=1; }
unset VERDICT_PR_WATCH

# no last_assistant_message: falls back to the transcript's last text
{ edit; say "Done.
Verdict: YES"; } >"$T/f.jsonl"
jq -n --arg t "$T/f.jsonl" '{hook_event_name:"Stop",transcript_path:$t}' | python3 "$H" >/dev/null 2>&1
[ $? -eq 0 ] && echo "ok   pass  verdict read from the transcript" || { echo "FAIL verdict read from the transcript"; fail=1; }
# agent-run's reviewer ends on JSON: no verdict asked, or the reply replaces the answer
edit >"$T/r.jsonl"
for role in reviewer builder; do
  jq -n --arg t "$T/r.jsonl" '{transcript_path:$t,last_assistant_message:"{\"lines\":[]}"}' | AGENT_ROLE=$role python3 "$H" >/dev/null 2>&1; rc=$?
  want=2; [ $role = builder ] || want=0
  [ $rc -eq $want ] && echo "ok   exit $rc AGENT_ROLE=$role" || { echo "FAIL AGENT_ROLE=$role exit $rc, want $want"; fail=1; }
done
# fail open
printf 'not json' | python3 "$H" >/dev/null 2>&1; [ $? -eq 0 ] && echo "ok   pass  malformed input" || { echo "FAIL malformed input"; fail=1; }
jq -n '{transcript_path:"/nope/x.jsonl",last_assistant_message:"x"}' | python3 "$H" >/dev/null 2>&1
[ $? -eq 0 ] && echo "ok   pass  missing transcript" || { echo "FAIL missing transcript"; fail=1; }
# T-154: a blocker that asks the founder for a key already saved in ~/.config/<project>/*.env is refused
mkdir -p "$T/cfg/bachelorhouse"; : >"$T/cfg/bachelorhouse/razorpay-test.env"
edit | run creds "Payments wired.
access: send the Razorpay test keys" "access: for a saved key (named by service)"
edit | run creds "Stuck.
Verdict: NO: needs the BachelorHouse API key, checked with grep -r KEY ." "NO verdict naming the project's key"
edit | CWD=/home/claude-agent/work/wt/bh-client-t9 run creds "Stuck.
Verdict: NO: needs founder for the payment secret, checked with ls" "project from the cwd"
edit | run pass "Stuck.
Verdict: NO: razorpay-test.env has no RAZORPAY_WEBHOOK_SECRET, checked with grep -c WEBHOOK ~/.config/bachelorhouse/razorpay-test.env" "cites the .config path it checked"
{ user "go"; } | run pass "Done.
access: the Stripe key for Oplify" "a key nobody saved"
edit | run pass "Fixed the razorpay webhook.
Verdict: YES" "a key word outside a blocker line"
{ user "go"; } | CRED_ROOT="$T/none" run pass "Blocked.
access: send the Razorpay test keys" "no saved files: the ask stands"

[ -e "$T/failed" ] && fail=1
exit $fail
