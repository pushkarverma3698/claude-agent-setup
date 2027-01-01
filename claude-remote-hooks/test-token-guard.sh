#!/bin/bash
# Run: ./test-token-guard.sh   (no network, no tokens). Exit 0 = all cases pass.
H="$(dirname "$0")/token-guard.py"; T=$(mktemp -d); trap 'rm -r "$T"' EXIT
# fixture policy: the guard's repo rules come from routine-policy(.defaults).json, never from this machine's install
cat >"$T/defaults.json" <<'JSON'
{"repos": {
  "acme/task-api": {"bases": ["chore/integration"], "status": "local-ci", "runner": "ci-run", "task": "T-NNN",
    "format": "task-contract.md step 7", "branch": "^feat/t(\\d+)-", "builder": "Task API, task T-?(\\d+)\\b"},
  "widgets-co/widgets-api": {"bases": ["beta", "production"], "branch": "^feat/t(\\d+)-", "from": "production",
    "closes": "task"},
  "widgets-co/widgets-app": {"bases": ["beta", "production"], "branch": "^task/issue-(\\d+)-", "from": "production"},
  "solo-co/solo": {"bases": ["beta", "main"], "branch": "^feat/t(\\d+)-", "closes": "task", "promote": "auto",
    "optional": ["Vercel"]},
  "tap-co/tap": {"bases": ["beta", "main"], "branch": "^feat/t(\\d+)-", "promote": "tap"},
  "staged-co/staged": {"bases": ["beta", "main"], "task": "T-NNN", "format": "task-contract.md step 7",
    "branch": "^feat/t(\\d+)-"}}}
JSON
export TOKEN_GUARD_DEFAULTS="$T/defaults.json" TOKEN_GUARD_POLICY="$T/no-policy.json"
export CRED_ROOT="$T/cfg"   # T-154: saved founder credentials, written by the cases that need them
seq 1 1000 >"$T/big.txt"; seq 1 2000 >"$T/huge.txt"; seq 1 20 >"$T/small.txt"; seq 1 20 >"$T/small2.txt"
fail=0
run() { # run <expect: deny|allow|wrap|ctx> <json>
  out=$(printf '%s' "$2" | python3 "$H" 2>/dev/null); rc=$?
  case "$1" in
    deny) [ $rc -eq 2 ] ;;
    allow) [ $rc -eq 0 ] && [ -z "$out" ] ;;
    wrap) [ $rc -eq 0 ] && grep -q 'merge refused' <<<"$out" ;;
    heavy) [ $rc -eq 0 ] && grep -q 'heavy-slot' <<<"$out" ;;
    ctx) [ $rc -eq 0 ] && grep -q 'Keep going' <<<"$out" && ! grep -qi 'stop' <<<"$out" ;;
  esac && echo "ok   $1  $3" || { echo "FAIL $1  $3 (rc=$rc)"; fail=1; }
}
b() { printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$T" "$(jq -Rn --arg c "$1" '$c')"; }
run deny  "$(b 'for f in src/*.ts; do cat $f; done')" "cat loop"
run deny  "$(b 'find . -name "*.ts" | xargs cat')" "xargs cat"
run deny  "$(b 'find . -name "*.ts" -exec cat {} \;')" "-exec cat"
run deny  "$(b 'cat src/*.ts')" "cat glob"
run deny  "$(b 'cat big.txt')" "cat 1000-line file"
run deny  "$(b "sed -n '1,900p' big.txt")" "sed huge range"
run deny  "$(b 'head -n 2000 big.txt')" "head 2000"
run allow "$(b 'cat small.txt small2.txt')" "cat two small files"
run allow "$(b 'cat big.txt | grep 5')" "cat piped to grep"
run allow "$(b 'cat > out.txt <<EOF
x
EOF')" "heredoc write"
run allow "$(b "sed -n '10,80p' big.txt")" "sed small range"
run allow "$(b "sed -n '1,700p' big.txt")" "sed 700-line range (T-131)"
run allow "$(b 'tail -n 600 big.txt')" "tail 600 (T-131)"
run allow "$(b 'git log | head -n 500 > log.txt')" "head to file"
run allow "$(b 'git status')" "plain command"
run heavy "$(b 'npm run verify')" "npm run verify takes a slot"
run heavy "$(b 'npm ci')" "npm ci takes a slot"
run heavy "$(b 'cd x && pnpm install --frozen-lockfile')" "pnpm install takes a slot"
run heavy "$(b 'cd x && pnpm test')" "pnpm test takes a slot"
run heavy "$(b 'npx tsc --noEmit')" "npx tsc takes a slot"
run heavy "$(b 'pnpm -C packages/app install')" "pnpm -C dir install takes a slot"
run heavy "$(b 'npm --prefix web ci')" "npm --prefix web ci takes a slot"
run heavy "$(b 'pnpm --filter api i --frozen-lockfile')" "pnpm --filter api i takes a slot"
run allow "$(b 'npm view left-pad version')" "npm view not queued"
run deny  "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"mcp__claude_ai_Google_Drive__create_file\",\"tool_input\":{\"content\":\"$(head -c 6000 /dev/zero | tr '\0' a)\"}}" "Drive create_file 6K"
run allow '{"hook_event_name":"PreToolUse","tool_name":"mcp__claude_ai_Gmail__create_draft","tool_input":{"body":"short email with a link"}}' "short email"
run deny  "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"Read\",\"cwd\":\"$T\",\"tool_input\":{\"file_path\":\"$T/huge.txt\"}}" "Read whole 2000-line file"
run allow  "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"Read\",\"cwd\":\"$T\",\"tool_input\":{\"file_path\":\"$T/big.txt\"}}" "Read whole 1000-line file (T-131)"
run allow "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"Read\",\"cwd\":\"$T\",\"tool_input\":{\"file_path\":\"$T/big.txt\",\"offset\":1,\"limit\":200}}" "Read with limit"
run allow "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"Read\",\"cwd\":\"$T\",\"tool_input\":{\"file_path\":\"$T/small.txt\"}}" "Read small file"
run ctx   '{"hook_event_name":"SessionStart","source":"compact"}' "after compaction"
run allow '{"hook_event_name":"SessionStart","source":"startup"}' "normal start"
run allow 'not json' "malformed input"
# PR guards (2026-10-29: a phone PR merged into the task repo beta; phone PRs without "Closes T-NNN")
BH=acme/task-api
# the full task-contract.md step 7 format; REST is everything after the task line
export REST='## What changed\nx\n## Criteria\n- [x] C1: test\n## Spec refs\nC1\n## How it was verified\ny\n## Not verified\nnone\n## Risk\nlow\n'
printf "Closes T-127\n$REST" >"$T/good.md"
printf "$REST" >"$T/nocloses.md"
# 2026-10-29: the phone PR format (#80): Closes, but no criteria checklist, Spec refs or Risk
printf 'Checked first: x\n## What changed\nx\n## How it was verified\ny\n## NOT VERIFIED\nnone\nCloses T-204\n' >"$T/phone.md"
printf 'Fixes #12\nChecked first: x\nRoot cause: y\n' >"$T/oldwidgets.md"
run deny  "$(b "gh pr create -R $BH --base beta --title t --body-file good.md")" "task-repo PR into beta refused"
run deny  "$(b "gh pr create -R $BH --title t --body-file good.md")" "task-repo PR without --base refused"
run deny  "$(b "gh pr create -R $BH --base chore/integration --title t --body-file nocloses.md")" "task-repo PR without Closes/Part of refused"
printf "Part of T-127\n$REST" >"$T/partnoleft.md"
run deny  "$(b "gh pr create -R $BH --base chore/integration --title t --body-file $T/partnoleft.md")" "task-repo PR with Part of but no Left: refused"
run allow "$(b "gh pr create --draft -R $BH --base chore/integration --title t --body-file $T/good.md")" "task-repo PR with base, Closes and sections"
run deny  "$(b "gh pr create --draft -R $BH --base chore/integration --title t --body-file $T/phone.md")" "task-repo PR in the old phone format (no criteria, Spec refs, Risk) refused"
o=$(printf '%s' "$(b "gh pr create -R $BH --base chore/integration --title t --body-file $T/phone.md")" | python3 "$H" 2>&1 >/dev/null)
grep -q 'criteria checklist.*Spec refs.*Risk.*task-contract.md' <<<"$o" && echo "ok   refusal names each missing part and task-contract.md" || { echo "FAIL refusal text: $o"; fail=1; }
run allow "$(b "gh pr create -R $BH --base chore/integration --title t --body 'Closes T-127
## What changed
## Criteria
- [x] C1: test
## Spec refs
## How it was verified
## Not verified
## Risk'")" "task-repo PR with an inline --body opening on Closes"
run allow "$(b "gh pr create -R widgets-co/widgets-api --base beta --title t --body \"## What changed
x
## How it was verified
## Not verified\"")" "widgets PR with an inline --body opening on a heading"
run deny  "$(b "gh pr create -R widgets-co/widgets-api --base beta --title t --body-file oldwidgets.md")" "widgets PR without the three sections refused"
run allow "$(b "gh pr create -R widgets-co/widgets-api --base production --head beta --title promote --body x")" "widgets promotion PR to production"
# 2026-11-27: FounderOS promotes beta -> main; only `production` was exempt, so every promotion PR was refused for task sections
run allow "$(b "gh pr create -R solo-co/solo --base main --head chore/promote-x --title promote --body x")" "promotion PR to main (a later base) needs no task sections"
run deny  "$(b "gh pr create -R solo-co/solo --base beta --head feat/t5-x --title t --body x")" "a PR to the integration base still needs them"
run allow "$(b "gh pr create -R someone/other --base main --title t --body x")" "other repos untouched"
# closes=task (2026-10-30, T-ids since 2026-11-27): a PR that closes T-N comes from feat/t<N>-*, the branch the queue and the claim see
printf '## What changed\nx\n## How it was verified\ny\n## Not verified\nnone\nCloses T-12\n' >"$T/closes12.md"
printf 'fixes  T-12\n## What changed\nx\n## How it was verified\ny\n## Not verified\nnone\n' >"$T/fixes12.md"
printf '## What changed\nx\n## How it was verified\ny\n## Not verified\nnone\n' >"$T/noissue.md"
OPA=widgets-co/widgets-api
run deny  "$(b "gh pr create -R $OPA --base beta --head fix/login --title t --body-file closes12.md")" "issue PR from an off-contract branch refused"
run deny  "$(b "gh pr create -R $OPA --base beta --head feat/t13-login --title t --body-file fixes12.md")" "issue PR from another issue's branch refused"
run deny  "$(b "gh pr create -R $OPA --base beta --head feat/t120-x --title t --body-file closes12.md")" "t120 branch does not close T-12"
run deny  "$(b "gh pr create -R $OPA --base beta --title t --body-file closes12.md")" "issue PR with no --head outside a git dir refused"
# 2026-11-27: `git checkout -B <branch> && gh pr create --base …` read the -B of git as the PR base
run allow "$(b "git checkout -q -B chore/promote-x origin/main && git push -q -u origin HEAD; gh pr create --draft -R widgets-co/widgets-api --base production --head chore/promote-x --title promote --body x 2>&1|tail -1")" "promotion PR after git checkout -B: base read from gh pr create"
run deny  "$(b "git checkout -B beta origin/beta && gh pr create -R $OPA --base main --title t --body-file noissue.md")" "a git -B beta does not stand in for the PR base"
run deny  "$(b "git switch -C x && gh pr create -R widgets-co/widgets-api --base beta --head fix/login --title t --body-file closes12.md && git checkout -B feat/t12-x")" "head read from gh pr create, not a later git command"
run allow "$(b "gh pr create -R $OPA --base beta --head feat/t12-login --title t --body-file closes12.md")" "issue PR from feat/t12-* allowed"
run allow "$(b "gh pr create -R $OPA --base beta -H feat/t12-login --title t --body-file fixes12.md")" "issue PR via -H allowed"
run allow "$(b "gh pr create -R $OPA --base beta --head fix/login --title t --body-file noissue.md")" "PR closing no issue keeps any branch"
run allow "$(b "gh pr create -R widgets-co/widgets-app --base beta --head fix/login --title t --body-file closes12.md")" "repo without closes= untouched"
git init -q -b feat/t12-login "$T/op12" && git init -q -b fix/login "$T/opfix"
run allow "$(b "cd $T/op12 && gh pr create -R $OPA --base beta --title t --body-file $T/closes12.md")" "issue PR with no --head from a feat/t12-* checkout allowed"
run deny  "$(b "cd $T/opfix && gh pr create -R $OPA --base beta --title t --body-file $T/closes12.md")" "issue PR with no --head from a fix/* checkout refused"
o=$(printf '%s' "$(b "gh pr create -R $OPA --base beta --head fix/login --title t --body-file closes12.md")" | python3 "$H" 2>&1 >/dev/null)
grep -q 'claim-branch widgets-co/widgets-api feat/t12-<slug> production' <<<"$o" && echo "ok   msg   issue refusal names the claim command" || { echo "FAIL msg   issue refusal: $o"; fail=1; }
run wrap  "$(b "gh pr merge 84 -R $BH --squash --delete-branch")" "merge gets a live base check"
run allow "$(b "gh pr view 84 -R $BH")" "pr view untouched"
run deny  "$(b "gh api repos/$BH/statuses/abc -f state=success -f context=local-ci")" "agents cannot post local-ci themselves"
run deny  "$(b "gh api -X POST repos/$BH/statuses/abc -f state=success -f context=local-ci")" "local-ci post with -X POST refused"
run deny  "$(b "gh api repos/$BH/statuses/abc --method POST -f state=success -f context=local-ci")" "local-ci post with --method POST refused"
run deny  "$(b "gh api repos/$BH/statuses/abc -F context=local-ci -F state=success")" "local-ci post with -F refused"
run deny  "$(b "echo go && gh api repos/$BH/statuses/abc --raw-field context=local-ci -f state=success --jq '.a | .b'")" "local-ci post after && with a jq pipe refused"
run deny  "$(b "curl -X POST -H 'Authorization: token x' -d '{\"state\":\"success\",\"context\":\"local-ci\"}' https://api.github.com/repos/$BH/statuses/abc")" "curl POST of local-ci refused"
run allow "$(b "gh api repos/$BH/statuses/abc --jq '.[] | select(.context==\"local-ci\")'")" "read of local-ci statuses with jq select (2026-10-30 false positive)"
run allow "$(b "gh api repos/$BH/statuses/abc --jq '.[] | select(.context == \"local-ci\") | .state'")" "read with spaced jq select"
run allow "$(b "gh api -X GET repos/$BH/statuses/abc -f per_page=5 --jq '.[]|select(.context==\"local-ci\")'")" "explicit GET read"
# T-259: only `review-pr ... --post` posts routine/review; every other way to write that status is refused, success or failure
rv() { # rv <expect: deny|allow> <command> <label>: a deny must name the one-command review
  out=$(printf '%s' "$(b "$2")" | python3 "$H" 2>&1); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] && grep -q 'review-pr --pr <n> --repo <owner/repo> --task T-NNN --project <p> --post' <<<"$out" ;; allow) [ $rc -eq 0 ] ;; esac \
    && echo "ok   $1  $3" || { echo "FAIL $1  $3 (rc=$rc) $out"; fail=1; }
}
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f context=routine/review -f description=ok" "routine/review success post refused"
rv deny  "gh api repos/$BH/statuses/abc -f state=failure -f context=routine/review" "routine/review failure post refused"
rv deny  "gh api repos/$BH/statuses/abc -f context=routine/review -f state=success" "routine/review post, flags in the other order"
rv deny  "gh api -X POST repos/$BH/statuses/abc -F context=routine/review -F state=success" "routine/review post with -X POST and -F"
rv deny  "gh api repos/$BH/statuses/abc --field state=success --raw-field context=routine/review" "routine/review post with --field and --raw-field"
rv deny  "gh api repos/$BH/statuses/abc -f 'context=routine/review' -f state=success" "routine/review post with a quoted field"
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f context=\"routine/review\" --jq '.a | .b'" "routine/review post with a jq pipe"
rv deny  "echo go && gh api repos/$BH/statuses/abc -f context=routine/review -f state=success" "routine/review post after &&"
rv deny  "bash -c 'gh api repos/$BH/statuses/abc -f context=routine/review -f state=success'" "routine/review post inside bash -c"
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f context=\$CTX" "status post whose context is a variable"
printf '{"state":"success","context":"routine/review"}' >"$T/st-bad.json"; printf '{"state":"success","context":"build"}' >"$T/st-ok.json"
rv deny  "gh api repos/$BH/statuses/abc --input $T/st-bad.json" "--input file naming routine/review refused"
rv deny  "gh api repos/$BH/statuses/abc --input $T/no-such-file.json" "--input file that cannot be read refused"
rv deny  "cat $T/st-ok.json | gh api repos/$BH/statuses/abc --input -" "--input from a pipe cannot be read, refused"
rv deny  "gh api repos/$BH/statuses/abc --input - <<EOF
{\"state\":\"success\",\"context\":\"routine/review\"}
EOF" "--input - heredoc naming routine/review refused"
rv allow "gh api repos/$BH/statuses/abc --input $T/st-ok.json" "--input file for another context allowed"
rv deny  "curl -X POST -H 'Authorization: token x' -d '{\"state\":\"success\",\"context\":\"routine/review\"}' https://api.github.com/repos/$BH/statuses/abc" "curl POST of routine/review refused"
rv deny  "curl -s --data '{\"context\":\"routine/review\",\"state\":\"failure\"}' https://api.github.com/repos/$BH/statuses/abc" "curl --data of routine/review refused"
rv allow "gh api repos/$BH/statuses/abc -f state=success -f context=build -f description=ok" "another context allowed"
rv allow "gh api repos/$BH/statuses/abc --jq '.[] | select(.context==\"routine/review\") | .description'" "read of routine/review with jq select allowed"
rv allow "gh api -X GET repos/$BH/statuses/abc -f per_page=5 --jq '.[]|select(.context==\"routine/review\")'" "explicit GET read allowed"
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f \"context=routine/rev\"\"iew\"" "context split by quotes refused"
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f context=routine\\/review" "context with a backslash refused"
rv deny  "gh api repos/$BH/statuses/abc -f state=success -f context=routine'/'review" "context with a quoted slash refused"
rv deny  "echo '{\"context\":\"routine/review\"}' > $T/st-ok.json && gh api repos/$BH/statuses/abc --input $T/st-ok.json" "input file written in the same command refused"
rv deny  "jq -n '{context: (\"routine\" + \"/x\")}' | tee $T/st-ok.json; gh api repos/$BH/statuses/abc --input $T/st-ok.json" "input file teed in the same command refused"
rv deny  "curl -X POST -d @$T/st-bad.json https://api.github.com/repos/$BH/statuses/abc" "curl body file naming routine/review refused"
rv allow "curl -X POST -d @$T/st-ok.json https://api.github.com/repos/$BH/statuses/abc" "curl body file for another context allowed"
rv deny  "python3 -c \"import subprocess;subprocess.run(['gh','api','repos/o/r/statuses/abc','-f','context=routine/review'])\"" "python one-liner refused"
rv allow "python3 -c \"print('statuses of routine/review')\"" "python that calls nothing allowed"
rv allow "review-pr --pr 5 --repo $BH --task T-259 --project p --post" "review-pr --post itself allowed"
rv allow "git commit -m 'docs: gh api statuses context=routine/review is refused'" "commit message naming it allowed"
run allow "$(b "curl -s https://api.github.com/repos/$BH/statuses/abc | grep local-ci")" "curl read untouched"
run allow "$(b "ci-run 77")" "ci-run itself untouched (it posts from its own script, outside the hook)"
run allow "$(b "ci-run 84 > /tmp/ci-run-84.log 2>&1")" "ci-run itself runs"
# the wrapped merge runs only when the PR's base is the merge base and, for the task repo, the head commit
# has local-ci=success (fake gh: view prints url + base + head sha, api prints the local-ci state)
mkdir -p "$T/bin"; cat >"$T/bin/gh" <<'GH'
#!/bin/bash
[ "$2" = view ] && grep -q -- '--json body' <<<"$*" && { printf '%b\n' "${FAKE_BODY-Closes T-1\n$REST}"; exit 0; }
[ "$2" = view ] && grep -q -- '--json headRefName' <<<"$*" && { echo "${FAKE_HEAD-feat/t1-x}"; exit 0; }
GREEN_ROLLUP='[{"__typename":"CheckRun","name":"test","status":"COMPLETED","conclusion":"SUCCESS"}]'
[ "$2" = view ] && grep -q -- '--json statusCheckRollup' <<<"$*" && { echo "${FAKE_ROLLUP-$GREEN_ROLLUP}"; exit 0; }
[ "$2" = view ] && { echo "https://github.com/${FAKE_REPO-acme/task-api}/pull/$3 $FAKE_BASE abc1234def5678"; exit 0; }
[ "$1" = api ] && grep -q '/compare/' <<<"$*" && { echo "$FAKE_CMP"; exit 0; }
[ "$1" = api ] && { grep -q 'commits/abc1234def5678/status' <<<"$*" && echo "${FAKE_CI-success}"; exit 0; }
echo "MERGED $3"
GH
chmod +x "$T/bin/gh"
w=$(printf '%s' "$(b "gh pr merge 77 -R $BH --squash")" | python3 "$H" | jq -r .hookSpecificOutput.updatedInput.command)
o=$(FAKE_BASE=beta PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
[ $r -ne 0 ] && ! grep -q MERGED <<<"$o" && grep -q "merge refused: PR 77 targets beta" <<<"$o" && echo "ok   merge into beta refused at run time" || { echo "FAIL merge into beta: rc=$r $o"; fail=1; }
o=$(FAKE_BASE=chore/integration PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
[ $r -eq 0 ] && grep -q "MERGED 77" <<<"$o" && echo "ok   merge into the integration branch runs" || { echo "FAIL merge into integration: rc=$r $o"; fail=1; }
for ci in failure pending ""; do  # 2026-10-29: PRs #80-#88 merged with every GitHub check red; ci-run is the gate
  o=$(FAKE_CI=$ci FAKE_BASE=chore/integration PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
  [ $r -ne 0 ] && ! grep -q MERGED <<<"$o" && grep -q "local-ci=${ci:-none}; run ci-run 77" <<<"$o" && echo "ok   merge refused at run time without local-ci success (${ci:-none})" || { echo "FAIL local-ci ${ci:-none}: rc=$r $o"; fail=1; }
done
# 2026-10-29: the task line is checked again at merge (body edited later, or a PR opened on github.com)
for body in "$REST" "Part of T-1\nno left line\n$REST" "see Closes T-1 in prose\n$REST" "$(cat "$T/phone.md")"; do
  o=$(FAKE_BODY=$body FAKE_BASE=chore/integration PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
  [ $r -ne 0 ] && ! grep -q MERGED <<<"$o" && grep -q "PR 77 body lacks" <<<"$o" && echo "ok   merge refused at run time: body '$body'" || { echo "FAIL body '$body': rc=$r $o"; fail=1; }
done
for body in "x\n- Closes T-1, T-2\n$REST" "Part of T-1\nLeft: AD3\n$REST" "Closes T-1\n${REST/How it was verified/How verified}"; do
  o=$(FAKE_BODY=$body FAKE_BASE=chore/integration PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
  [ $r -eq 0 ] && grep -q "MERGED 77" <<<"$o" && echo "ok   merge runs: body '$body'" || { echo "FAIL body '$body': rc=$r $o"; fail=1; }
done
# --pr-only (the laptop): PR guards only, and a merge is checked before it runs, never rewritten,
# so the laptop's permission prompts still apply to the command
lap() { # lap <expect: deny|allow> <base the fake gh reports> <command> <label>   (FAKE_CI from the caller)
  out=$(printf '%s' "$(b "$3")" | FAKE_BASE=$2 PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>/dev/null); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] ;; allow) [ $rc -eq 0 ] && [ -z "$out" ] ;; esac \
    && echo "ok   laptop $1  $4" || { echo "FAIL laptop $1  $4 (rc=$rc $out)"; fail=1; }
}
lap allow x 'cat big.txt' "cat limits are VPS-only"
lap deny  x "gh pr create -R $BH --base beta --title t --body-file good.md" "task-repo PR into beta refused"
lap deny  beta "gh pr merge 77 -R $BH --squash" "merge into beta refused before it runs"
lap allow chore/integration "gh pr merge 85 -R $BH --squash" "merge into the integration branch allowed, not rewritten"
FAKE_CI=failure lap deny chore/integration "gh pr merge 85 -R $BH --squash" "merge with local-ci failure refused"
FAKE_CI= lap deny chore/integration "gh pr merge 85 -R $BH --squash" "merge without a local-ci status refused"
FAKE_BODY='Part of T-1' lap deny chore/integration "gh pr merge 85 -R $BH --squash" "merge of a Part of PR without Left: refused"
FAKE_BODY="$(cat "$T/phone.md")" lap deny chore/integration "gh pr merge 85 -R $BH --squash" "merge of an old phone-format PR refused"
FAKE_BODY='## What changed' lap deny chore/integration "gh pr merge 85 -R $BH --squash" "merge without a task line refused"
lap deny  beta "gh pr merge https://github.com/acme/task-api/pull/77" "merge by URL checked too"
lap allow beta "gh pr merge 12 -R someone/scripts --squash" "other repos untouched"
lap deny  beta "gh pr merge -R $BH --squash" "merge of the current branch's PR checked too"
w=$(printf '%s' "$(b "gh pr merge --squash -R $BH")" | python3 "$H" | jq -r .hookSpecificOutput.updatedInput.command)
grep -q 'gh pr view  -R' <<<"$w" && ! grep -q 'view --squash' <<<"$w" && echo "ok   VPS wrapper reads the current branch's PR, not '--squash'" || { echo "FAIL no-number merge wrapper: $w"; fail=1; }
# 2026-11-30: the ship skill has the session promote beta -> main, but every merge into a later base was refused.
# A promotion merges there only from a chore/promote-* head, with --merge and --match-head-commit <full sha>.
SO=solo-co/solo; SHA=0123456789abcdef0123456789abcdef01234567; PM="--merge --match-head-commit $SHA"
FAKE_HEAD=chore/promote-x lap allow main "gh pr merge 9 -R $SO $PM" "promotion merge into main allowed"
FAKE_HEAD=chore/promote-x lap allow main "gh pr merge 9 -R $SO -m --match-head-commit=$SHA --delete-branch" "promotion merge with -m and --match-head-commit= allowed"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO --squash --match-head-commit $SHA" "promotion squash into main refused"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO --merge" "promotion merge without --match-head-commit refused"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO --merge --match-head-commit ${SHA:0:7}" "promotion merge pinned to a short sha refused"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM --admin" "promotion merge with --admin refused"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM --auto" "promotion merge with --auto refused"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM && gh pr merge 10 -R $SO --squash" "each merge's own flags are read: a second squash into main refused"
FAKE_HEAD=feat/t1-x lap deny main "gh pr merge 9 -R $SO $PM" "non-promotion head into main refused even with promotion flags"
FAKE_HEAD= lap deny main "gh pr merge 9 -R $SO $PM" "unknown head into main refused"
FAKE_HEAD=feat/t1-x lap allow beta "gh pr merge 9 -R $SO --squash" "task merge into the first base unchanged"
o=$(printf '%s' "$(b "gh pr merge 9 -R $SO --merge")" | FAKE_BASE=main FAKE_HEAD=chore/promote-x PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>&1 >/dev/null)
grep -q -- "--merge --match-head-commit <full head sha>" <<<"$o" && echo "ok   msg   promotion refusal names the flags" || { echo "FAIL promotion msg: $o"; fail=1; }
vp() { # vp <expect: merged|refused> <head> <base> <merge command> <label>: the VPS wrapper at run time
  w=$(printf '%s' "$(b "$4")" | python3 "$H" | jq -r .hookSpecificOutput.updatedInput.command)
  o=$(FAKE_REPO=${VR-$SO} FAKE_HEAD=$2 FAKE_BASE=$3 PATH="$T/bin:$PATH" bash -c "$w" 2>&1); r=$?
  case "$1" in merged) [ $r -eq 0 ] && grep -q "MERGED 9" <<<"$o" ;; refused) [ $r -ne 0 ] && ! grep -q MERGED <<<"$o" && grep -q 'merge refused' <<<"$o" ;; esac \
    && echo "ok   VPS $1  $5" || { echo "FAIL VPS $1  $5 (rc=$r $o)"; fail=1; }
}
vp merged  chore/promote-x main "gh pr merge 9 -R $SO $PM" "promotion merge into main runs"
vp refused feat/t1-x       main "gh pr merge 9 -R $SO $PM" "non-promotion head into main refused at run time"
vp refused chore/promote-x main "gh pr merge 9 -R $SO --squash" "promotion squash into main refused at run time"
vp refused chore/promote-x main "gh pr merge 9 -R $SO --merge" "promotion merge without a pinned sha refused at run time"
vp merged  feat/t1-x       beta "gh pr merge 9 -R $SO $PM" "promotion flags into the first base still merge"
# T-154 (founder, 2026-12-14): promotions merge on green CI with no tap when the conf says PROMOTE=auto; PROMOTE=tap
# leaves them to the founder's card; any promotion waits until every check (optional ones aside) is green
RED='[{"__typename":"CheckRun","name":"test","status":"COMPLETED","conclusion":"FAILURE"}]'
PEND='[{"__typename":"CheckRun","name":"test","status":"IN_PROGRESS","conclusion":""}]'
OPTRED='[{"__typename":"CheckRun","name":"test","status":"COMPLETED","conclusion":"SUCCESS"},{"__typename":"StatusContext","context":"Vercel","state":"FAILURE"}]'
SUPER='[{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"CANCELLED","startedAt":"1"},{"__typename":"CheckRun","name":"test","workflowName":"ci","status":"COMPLETED","conclusion":"SUCCESS","startedAt":"2"}]'
FAKE_ROLLUP=$RED     FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion with a red check refused"
FAKE_ROLLUP=$PEND    FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion with a running check refused"
FAKE_ROLLUP='[]'     FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion with no checks refused"
FAKE_ROLLUP=$OPTRED  FAKE_HEAD=chore/promote-x lap allow main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion: only an optional check red merges"
FAKE_ROLLUP=$SUPER   FAKE_HEAD=chore/promote-x lap allow main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion: a superseded cancelled run is ignored"
FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R tap-co/tap $PM" "PROMOTE=tap promotion refused: the founder taps it"
FAKE_HEAD=feat/t1-x lap allow beta "gh pr merge 9 -R tap-co/tap --squash" "PROMOTE=tap leaves merges into the first base alone"
o=$(printf '%s' "$(b "gh pr merge 9 -R tap-co/tap $PM")" | FAKE_BASE=main FAKE_HEAD=chore/promote-x PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>&1 >/dev/null)
grep -q "PROMOTE=tap" <<<"$o" && echo "ok   msg   tap refusal names PROMOTE=tap" || { echo "FAIL tap msg: $o"; fail=1; }
o=$(printf '%s' "$(b "gh pr merge 9 -R $SO $PM")" | FAKE_ROLLUP=$RED FAKE_BASE=main FAKE_HEAD=chore/promote-x PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>&1 >/dev/null)
grep -q "not green yet: test=failure" <<<"$o" && echo "ok   msg   red refusal names the check" || { echo "FAIL red msg: $o"; fail=1; }
FAKE_ROLLUP=$RED    vp refused chore/promote-x main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion with a red check refused at run time"
FAKE_ROLLUP=$OPTRED vp merged  chore/promote-x main "gh pr merge 9 -R $SO $PM" "PROMOTE=auto promotion, optional red only, merges at run time"
VR=tap-co/tap       vp refused chore/promote-x main "gh pr merge 9 -R tap-co/tap $PM" "PROMOTE=tap promotion refused at run time"
FAKE_ROLLUP=$RED    vp merged  feat/t1-x       beta "gh pr merge 9 -R $SO --squash" "the green gate is only for promotions (first base unchanged)"
# a task-line repo checks the body of a task merge; a promotion body names no single task (2026-11-30: FounderOS #1394)
ST=staged-co/staged
FAKE_BODY='## What changed' FAKE_HEAD=chore/promote-x lap allow main "gh pr merge 9 -R $ST $PM" "task-line promotion merge needs no task line"
FAKE_BODY='## What changed' FAKE_HEAD=chore/promote-x lap deny  main "gh pr merge 9 -R $ST --squash" "task-line promotion squash still refused"
FAKE_BODY='## What changed' FAKE_HEAD=feat/t1-x lap deny beta "gh pr merge 9 -R $ST --squash" "task-line merge into the first base still needs a task line"
FAKE_BODY='## What changed' VR=$ST vp merged  chore/promote-x main "gh pr merge 9 -R $ST $PM" "task-line promotion merge runs at run time"
FAKE_BODY='## What changed' VR=$ST vp refused feat/t1-x       beta "gh pr merge 9 -R $ST --squash" "task-line merge without a task line refused at run time"
FAKE_BODY='## What changed' VR=$ST vp refused feat/t1-x       main "gh pr merge 9 -R $ST $PM" "task-line non-promotion head into main refused at run time"
# a sync (main -> beta) after a promotion names no task either (2026-11-30: FounderOS #1392)
FAKE_BODY='## What changed' FAKE_HEAD=main lap allow beta "gh pr merge 9 -R $ST $PM" "task-line sync from main needs no task line"
FAKE_BODY='## What changed' FAKE_HEAD=main lap deny  beta "gh pr merge 9 -R $ST --squash" "task-line sync squash refused"
FAKE_BODY='## What changed' FAKE_HEAD=main lap deny  beta "gh pr merge 9 -R $ST --merge" "task-line sync without a pinned sha refused"
FAKE_BODY='## What changed' FAKE_HEAD=feat/t1-x lap deny beta "gh pr merge 9 -R $ST $PM" "promotion flags do not excuse a task PR's body"
o=$(printf '%s' "$(b "gh pr merge 9 -R $ST --squash")" | FAKE_BASE=beta FAKE_HEAD=main FAKE_BODY=x PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>&1 >/dev/null)
grep -q "sync PR 9 from main merges only with" <<<"$o" && echo "ok   msg   sync refusal names the flags" || { echo "FAIL sync msg: $o"; fail=1; }
FAKE_BODY='## What changed' VR=$ST vp merged  main      beta "gh pr merge 9 -R $ST $PM" "task-line sync merges at run time"
FAKE_BODY='## What changed' VR=$ST vp refused main      beta "gh pr merge 9 -R $ST --squash" "task-line sync squash without a task line refused at run time"
FAKE_BODY='## What changed' VR=$ST vp refused feat/t1-x beta "gh pr merge 9 -R $ST $PM" "promotion flags do not excuse a task PR's body at run time"
# claim before push (2026-10-29: T-247 built twice): a task-repo feat/t<id>-* push needs the branch on GitHub already
G="$T/gh/acme/task-api.git"; mkdir -p "$G"; git init -q --bare "$G"
git init -q "$T/tr" && git -C "$T/tr" remote add origin "$G" && git -C "$T/tr" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
git -C "$T/tr" push -q origin HEAD:refs/heads/feat/t247-disputes HEAD:refs/heads/routine-wip/nightly/r1/feat/t205-x 2>/dev/null
git -C "$T/tr" checkout -q -b feat/t205-x
p() { printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$T/tr" "$(jq -Rn --arg c "$1" '$c')"; }
pr() { out=$(printf '%s' "$(p "$2")" | python3 "$H" $4 2>/dev/null); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] ;; allow) [ $rc -eq 0 ] && [ -z "$out" ] ;; esac \
    && echo "ok   $1  $3 $4" || { echo "FAIL $1  $3 $4 (rc=$rc $out)"; fail=1; }; }
for m in "" --pr-only; do
  pr deny  "git push -u origin feat/t247-ownership-disputes" "unclaimed task branch refused" $m
  pr deny  "git push" "unclaimed current branch refused (only a routine-wip copy exists)" $m
  pr deny  "git -C $T/tr push origin HEAD:refs/heads/feat/t1-new" "unclaimed refspec dest refused" $m
  pr allow "git push origin feat/t247-disputes" "claimed task branch pushes" $m
  pr allow "git push --force-with-lease origin feat/t247-disputes" "force-with-lease on a claimed branch" $m
  pr deny  "git push -f origin feat/t247-disputes" "plain --force on a task branch refused" $m
  pr deny  "git push origin +feat/t247-disputes" "+refspec force refused" $m
  pr allow "git push origin HEAD:routine-wip/nightly/r2/feat/t205-x" "routine-wip pushes untouched" $m
  pr allow "git push origin --delete feat/t1-old" "branch delete untouched" $m
done
run allow "$(b 'git push origin feat/t1-x')" "push in a non-task-repo repo untouched"
# commitlint before push (T-66): commits no remote has yet are linted with the repo's own commitlint; a bad subject is
# refused before the PR exists, with advice that needs no force-push. No config, or no local binary: CI is the gate.
CL="$T/cl"; git init -q --bare "$T/cl-origin.git"; git init -q "$CL"; git -C "$CL" remote add origin "$T/cl-origin.git"
gc() { GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z git -C "$CL" -c user.email=t@t -c user.name=t commit -q --allow-empty -m "$1"; }
gc 'bad pushed subject'; git -C "$CL" push -q origin HEAD:refs/heads/main 2>/dev/null; git -C "$CL" fetch -q origin
mkdir -p "$CL/node_modules/.bin"; echo 'module.exports = {}' >"$CL/commitlint.config.js"
cat >"$CL/node_modules/.bin/commitlint" <<'SH'
#!/bin/sh
# stand-in: one message on stdin; fails when its subject lacks a conventional type
m=$(cat); printf '%s\n' "$m" | head -1 >>"$CL_LOG"
printf '%s\n' "$m" | head -1 | grep -Eq '^(feat|fix|chore)(\(.+\))?: ' || { echo "subject may not be empty [subject-empty]"; exit 1; }
exit 0
SH
chmod +x "$CL/node_modules/.bin/commitlint"; export CL_LOG="$T/cl.log"
q() { out=$(printf '%s' "$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$CL" "$(jq -Rn --arg c "$1" '$c')")" | python3 "$H" 2>&1 >/dev/null); rc=$?
  case "$2" in deny) [ $rc -eq 2 ] && grep -q -- "$4" <<<"$out" ;; allow) [ $rc -eq 0 ] ;; esac \
    && echo "ok   $2  $3" || { echo "FAIL $2  $3 (rc=$rc $out)"; fail=1; }; }
P="git push origin HEAD:refs/heads/x"
q "$P" allow "nothing unpushed: bad pushed history is not re-linted"
gc 'feat(x): good'; q "$P" allow "good unpushed subject pushes"
! grep -q 'bad pushed subject' "$CL_LOG" && grep -qx 'feat(x): good' "$CL_LOG" && echo "ok   only unpushed messages are linted" || { echo "FAIL range: $(cat "$CL_LOG")"; fail=1; }
gc 'bad subject'; q "$P" deny "bad unpushed subject refused with the rule name" "subject-empty"
q "$P" deny "refusal advises amend, not force" "git commit --amend"
git -C "$CL" reset -q --hard HEAD~1; git -C "$CL" checkout -q -b side HEAD~1; gc 'bad base subject'; git -C "$CL" push -q origin side 2>/dev/null
git -C "$CL" checkout -q -; GIT_COMMITTER_DATE=2026-01-01T00:00:00Z GIT_AUTHOR_DATE=2026-01-01T00:00:00Z git -C "$CL" -c user.email=t@t -c user.name=t merge -q --no-edit side
q "$P" allow "base merged in: its pushed commits are not re-linted (T-66 review)"
q "git push origin --delete x" allow "delete push not linted"
mv "$CL/node_modules/.bin/commitlint" "$CL/cl.off"; q "$P" allow "no local commitlint binary: CI is the gate"
mv "$CL/cl.off" "$CL/node_modules/.bin/commitlint"; rm "$CL/commitlint.config.js"; q "$P" allow "no commitlint config: untouched"
# owner check before push (2026-10-31: a session woken after a takeover pushed over the new owner's branch): every
# non-delete push runs `tracker check` in the push dir, in any repo; exit 5 (taken over) or 2 (error) refuses it.
mkdir -p "$T/fakebin" "$T/nobin"
cat >"$T/fakebin/tracker" <<'SH'
#!/bin/bash
echo "$PWD $*" >>"$FAKE_TRACKER_LOG"
[ -n "$FAKE_TRACKER_SLEEP" ] && sleep "$FAKE_TRACKER_SLEEP"
[ -n "$FAKE_TRACKER_ERR" ] && echo "$FAKE_TRACKER_ERR" >&2
exit "${FAKE_TRACKER_RC:-0}"
SH
chmod +x "$T/fakebin/tracker"
PY=$(command -v python3); export FAKE_TRACKER_LOG="$T/tracker.calls"
PK_GIT="$T/pack"; git init -q "$PK_GIT" 2>/dev/null; git -C "$PK_GIT" remote add origin "$T/gh/acme/design-pack.git" 2>/dev/null
tk() { # tk <expect: deny|allow> <tracker rc> <path> <cwd> <command> <label> [stderr-must-contain]
  : >"$FAKE_TRACKER_LOG"
  out=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$4" \
    "$(jq -Rn --arg c "$5" '$c')" | FAKE_TRACKER_RC=$2 PATH="$3:/usr/bin:/bin" "$PY" "$H" $8 2>"$T/tk.err"); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] && grep -q "${7:-BLOCKED}" "$T/tk.err" ;; allow) [ $rc -eq 0 ] && [ -z "$out" ] ;; esac \
    && echo "ok   $1  $6 $8" || { echo "FAIL $1  $6 $8 (rc=$rc $(cat "$T/tk.err"))"; fail=1; }; }
calls() { wc -l <"$FAKE_TRACKER_LOG" | tr -d ' '; }
for m in "" --pr-only; do
  FAKE_TRACKER_ERR="tracker: taken over by someone-else: stop, do not push" \
    tk deny  5 "$T/fakebin" "$T/tr" "git push origin feat/t247-disputes" "taken-over session's push refused with tracker's stderr" "taken over by someone-else" $m
  [ "$(calls)" = 1 ] && grep -q "/tr check\$" "$FAKE_TRACKER_LOG" && echo "ok   tracker check ran once in the push dir" || { echo "FAIL tracker call: $(cat "$FAKE_TRACKER_LOG")"; fail=1; }
  FAKE_TRACKER_ERR="tracker: no token" tk deny 2 "$T/fakebin" "$T/tr" "git push origin feat/t247-disputes" "tracker config/API error fails closed" "no token" $m
  tk allow 0 "$T/fakebin" "$T/tr" "git push origin feat/t247-disputes" "still the owner: push allowed" "" $m
  FAKE_TRACKER_ERR="tracker: taken over by x" tk deny 5 "$T/fakebin" "$T/pack" "git push origin chore/x" "taken over in a repo outside the claimed list: refused" "taken over by x" $m
  FAKE_TRACKER_ERR="tracker: taken over by x" tk deny 5 "$T/fakebin" "$T" "git -C $T/pack push origin chore/x" "git -C dir is the check dir" "taken over by x" $m
  tk allow 0 "$T/nobin" "$T/tr" "git push origin feat/t247-disputes" "tracker not installed: skipped" "" $m
  tk allow 5 "$T/fakebin" "$T/tr" "git push origin --delete feat/t1-old" "delete push: tracker not called" "" $m
  [ "$(calls)" = 0 ] && echo "ok   delete push never reached tracker" || { echo "FAIL delete push called tracker"; fail=1; }
  FAKE_TRACKER_SLEEP=3 TOKEN_GUARD_TRACKER_TIMEOUT=1 tk deny 0 "$T/fakebin" "$T/tr" "git push origin feat/t247-disputes" "tracker timeout fails closed" "timed out" $m
done
# exact owner/repo (2026-10-29: the nightly lead, cwd in a task-api worktree, ran `R=<design pack>;
# gh pr create -R $R --base main`; `$R` was not read and the design-pack backlog PR got the task-repo rules)
PK="$T/gh/acme/design-pack.git"; mkdir -p "$PK"; git init -q --bare "$PK"
git init -q "$T/pack" && git -C "$T/pack" remote add origin "$PK"
printf 'Backlog status: 57/117 done.\n' >"$T/pack.md"
q() { # q <expect: deny|allow> <cwd> <command> <label> [--pr-only]
  out=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$2" \
    "$(jq -Rn --arg c "$3" '$c')" | python3 "$H" $5 2>/dev/null); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] ;; allow) [ $rc -eq 0 ] && [ -z "$out" ] ;; esac \
    && echo "ok   $1  $4 $5" || { echo "FAIL $1  $4 $5 (rc=$rc $out)"; fail=1; }; }
for m in "" --pr-only; do
  q allow "$T/tr" "R=acme/design-pack; gh pr create -R \$R --base main --head chore/backlog-status-2026-10-29b --title t --body-file $T/pack.md" "design-pack PR via -R \$R from a task-repo cwd" $m
  q allow "$T/tr" "cd $T/pack && R=\$(git remote get-url origin | sed -E 's#.*github.com[:/]##'); gh pr create -R \$R --base main --title t --body-file $T/pack.md && gh pr merge -R \$R --squash --delete-branch chore/x" "design-pack PR + merge via cd and R=\$(...)" $m
  q allow "$T/tr" "gh pr create -R acme/design-pack --base main --title t --body-file $T/pack.md" "design-pack PR via literal -R from a task-repo cwd" $m
  q allow "$T/tr" "gh pr create -R someone/task-api --base main --title t --body-file $T/nocloses.md" "same repo name, other owner untouched" $m
  q allow "$T/tr" "gh pr create -R acme/task-api-v2 --base main --title t --body-file $T/nocloses.md" "longer repo name untouched" $m
  q deny  "$T/pack" "gh pr create -R $BH --base chore/integration --title t --body-file $T/nocloses.md" "task-repo PR without Closes still refused from a pack cwd" $m
  q deny  "$T/pack" "R=$BH; gh pr create -R \$R --base chore/integration --title t --body-file $T/nocloses.md" "task-repo PR without Closes refused via -R \$R" $m
  q deny  "$T/tr" "gh pr create --base chore/integration --title t --body-file $T/nocloses.md" "task-repo PR without Closes refused from a task-repo cwd (no -R)" $m
  q deny  "$T/pack" "gh pr create -R ACME/Task-API --base main --title t --body-file $T/good.md" "owner/repo case does not dodge the guard" $m
done
q allow "$T/pack" "gh pr merge 4 --squash" "design-pack merge is not wrapped"
q allow "$T/tr" "gh pr merge 4 -R acme/design-pack --squash" "design-pack merge by -R from a task-repo cwd is not wrapped"
q allow "$T/tr" "gh pr merge 12 -R someone/scripts --squash" "other repo merge is not wrapped"
o=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":"gh pr merge 77 --squash"}}' "$T/tr" | python3 "$H")
grep -q 'merge refused' <<<"$o" && grep -q -- "view 77 -R $BH" <<<"$o" && echo "ok   task-repo merge from a task-repo cwd (no -R) is wrapped with -R $BH" || { echo "FAIL task-repo cwd merge wrap: $o"; fail=1; }
U="https://github.com/$BH/pull/77"
o=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":"gh pr merge %s"}}' "$T/pack" "$U" | python3 "$H")
grep -q 'merge refused' <<<"$o" && echo "ok   task-repo merge by URL from a pack cwd is wrapped" || { echo "FAIL task-repo URL merge wrap: $o"; fail=1; }
# 2026-10-29 audit: merge_targets only matched `gh pr merge`, so the REST merge call and the GraphQL mutation
# skipped the base, task-line and local-ci checks. Strings are built from G so no hook on a laptop matches this file.
G='g''h'; OP=acme/task-api
printf 'mutation { mergePullRequest(input: {pullRequestId: "PR_x"}) { clientMutationId } }\n' >"$T/m.graphql"
printf 'query { viewer { login } }\n' >"$T/ok.graphql"
for m in "" --pr-only; do
  q deny  "$T/tr" "$G api -X PUT repos/$OP/pulls/90/merge -f merge_method=squash" "REST merge refused" $m
  q deny  "$T/pack" "$G api --method PUT /repos/$OP/pulls/90/merge" "REST merge with --method and leading slash refused" $m
  q deny  "$T/pack" "$G api --method=put repos/ACME/Task-API/pulls/90/merge" "REST merge: repo case and method case do not dodge" $m
  q deny  "$T/tr" "$G api repos/{owner}/{repo}/pulls/90/merge -X PUT" "REST merge with {owner}/{repo} placeholders from a task-repo cwd refused" $m
  q deny  "$T/tr" "R=$OP; $G api -X PUT repos/\$R/pulls/90/merge" "REST merge through \$R refused" $m
  q deny  "$T/pack" "$G api -X PUT repos/widgets-co/widgets-api/pulls/3/merge" "widgets REST merge refused" $m
  q deny  "$T/tr" "$G api graphql -f query='mutation { mergePullRequest(input:{pullRequestId:\"X\"}) { clientMutationId } }'" "GraphQL mergePullRequest refused" $m
  q deny  "$T/pack" "$G api graphql -f query='mutation { enablePullRequestAutoMerge(input:{pullRequestId:\"X\"}) { clientMutationId } }'" "GraphQL auto-merge refused" $m
  q deny  "$T/pack" "$G api graphql -F query=@$T/m.graphql" "GraphQL mutation hidden in a query file refused" $m
  q deny  "$T/pack" "$G api -X POST repos/$OP/merges -f base=chore/integration -f head=feat/t1-x" "branch-merge API refused" $m
  q deny  "$T/tr" "$G api -X PATCH repos/$OP/git/refs/heads/chore/integration -f sha=abc" "moving the integration branch ref refused" $m
  q allow "$T/tr" "$G api repos/$OP/pulls/90" "PR read untouched" $m
  q allow "$T/tr" "$G api repos/$OP/pulls/90/merge" "GET is-merged check untouched" $m
  q allow "$T/tr" "$G api -X PATCH repos/$OP/pulls/78 -f base=chore/integration" "retargeting a PR untouched" $m
  q allow "$T/tr" "$G api -X PUT repos/someone/scripts/pulls/3/merge" "other repo's REST merge, named literally, untouched even from a task-repo cwd" $m
  q allow "$T/pack" "$G api graphql -F query=@$T/ok.graphql" "GraphQL read from a file untouched" $m
  q allow "$T/tr" "$G api repos/$OP/git/ref/heads/chore/integration" "reading the integration branch ref untouched" $m
done
# claim before dispatch (2026-10-29): a task-repo builder prompt needs the branch and claim sha its lead got from claim-branch,
# and GitHub (fake gh compare: "<status> <claim commit subject>") must show that claim commit on the branch
CL="chore(claim): reserve feat/t205-fulfil for one session"
P205="Task API, task T-205, new, branch feat/t205-fulfil claim abc1234, schema: no. Read /home/claude-agent/agent-jobs/task-contract.md and follow its \"## Build\" section."
d() { # d <expect: deny|allow> <compare answer> <prompt> <label> [--pr-only] [tool]
  out=$(printf '{"hook_event_name":"PreToolUse","tool_name":"%s","cwd":"%s","tool_input":{"description":"b","prompt":%s}}' "${6:-Agent}" "$T" \
    "$(jq -Rn --arg c "$3" '$c')" | FAKE_CMP=$2 PATH="$T/bin:$PATH" python3 "$H" $5 2>/dev/null); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] ;; allow) [ $rc -eq 0 ] && [ -z "$out" ] ;; esac \
    && echo "ok   $1  $4 $5" || { echo "FAIL $1  $4 $5 (rc=$rc $out)"; fail=1; }; }
for m in "" --pr-only; do
  d allow "identical $CL" "$P205" "builder on its claimed branch (tip is the claim)" $m
  d allow "ahead $CL" "${P205/new/resume branch feat/t205-fulfil}" "builder on a claimed branch with work on top" $m
  d allow "identical $CL" "$P205" "older Task tool name checked too" "$m" Task
  d allow "identical $CL" "Task API, task T-205, new, schema: no, branch feat/t205-fulfil claim abc1234." "branch read without a trailing full stop" $m
  d deny  "identical $CL" "Task API, task T-205, new, schema: no. Read task-contract.md" "builder without branch and claim refused" $m
  d deny  "identical $CL" "${P205/ claim abc1234/}" "builder without claim sha refused" $m
  d deny  "identical $CL" "${P205/feat\/t205-fulfil/feat/t214-coupons}" "branch of another task refused" $m
  d deny  "" "$P205" "no answer from GitHub (claim exit 3 left no sha, or network) refused" $m
  d deny  "diverged $CL" "$P205" "claim not on the branch refused" $m
  d deny  "identical feat(x): work" "$P205" "sha that is not a claim commit refused" $m
  d allow "" "Review PR 77 in acme/task-api and reply in 10 lines" "other agent prompts untouched" $m
done
# the generic marker `task <owner/repo>#<id>` (2026-10-30): any claimed repo in routine-policy, widgets included
OPI="widgets-co/widgets-api"
CLO="chore(claim): reserve feat/t42-login for one session"
PO="Repo $OPI, task $OPI#T-42, new, branch feat/t42-login claim abc1234, gate: pnpm test."
for m in "" --pr-only; do
  d allow "identical $CL" "task acme/task-api#T-205, new, branch feat/t205-fulfil claim abc1234." "task-repo marker form checked like the old phrase" $m
  d deny  "identical $CL" "task acme/task-api#205, new. Read task-contract.md" "task-repo marker without claim refused" $m
  d allow "identical $CLO" "$PO" "widgets builder on its claimed branch" $m
  d deny  "identical $CLO" "${PO/ claim abc1234/}" "widgets builder without claim sha refused" $m
  d deny  "identical $CLO" "${PO/t42-login/t7-other}" "widgets branch of another task refused" $m
  d deny  "identical $CLO" "${PO/branch feat\/t42-login/branch task/issue-42-login}" "branch outside the repo's pattern refused" $m
  d allow "" "Repo $OPI, T-42: summarise it" "widgets prompt without the marker untouched" $m
done
# routine-policy.json next to the hook (TOKEN_GUARD_POLICY in tests): it adds repos; a broken file keeps the defaults
printf '%s' '{"repos":{"acme/widgets":{"bases":["main"],"branch":"^task/w(\\d+)-"}}}' > "$T/pol.json"
printf '%s' '{"repos":' > "$T/bad.json"
CLW="chore(claim): reserve task/w9-x for one session"
TOKEN_GUARD_POLICY="$T/pol.json" d allow "identical $CLW" "task acme/widgets#9, branch task/w9-x claim abc1234" "repo added by the policy file: claimed builder runs" --pr-only
TOKEN_GUARD_POLICY="$T/pol.json" d deny  "identical $CLW" "task acme/widgets#9, new" "repo added by the policy file: unclaimed builder refused" --pr-only
TOKEN_GUARD_POLICY="$T/pol.json" d deny  "identical $CL" "${P205/ claim abc1234/}" "policy file keeps the default task-repo rule" --pr-only
TOKEN_GUARD_POLICY="$T/bad.json" d deny  "identical $CL" "${P205/ claim abc1234/}" "broken policy file falls back to the defaults" --pr-only
printf '%s' '{"repos":{"acme/widgets":{"bases":["main"],"branch":"^task/w("},"acme/quote":{"bases":["main'"'"'x"],"branch":"^q(\\d+)-"}}}' > "$T/badrx.json"
TOKEN_GUARD_POLICY="$T/badrx.json" d allow "" "task acme/widgets#9, new" "entry with a broken regex dropped, hook does not crash" --pr-only
TOKEN_GUARD_POLICY="$T/badrx.json" d allow "" "task acme/quote#9, new" "entry with a quote in a base dropped" --pr-only
TOKEN_GUARD_POLICY="$T/nope.json" d allow "" "task acme/widgets#9, new" "repo absent from every policy untouched" --pr-only
# waits are not the guard's business (T-96, 2026-12-08): the harness runs long commands in the background itself
w() { jq -cn --arg c "$1" --argjson bg "${2:-false}" '{hook_event_name:"PreToolUse",tool_name:"Bash",tool_input:{command:$c,run_in_background:$bg}}'; }
for a in "" --pr-only; do
  H_ARGS=$a
  wr() { out=$(printf '%s' "$2" | python3 "$H" $H_ARGS 2>/dev/null); rc=$?
    { [ "$1" = deny ] && [ $rc -eq 2 ]; } || { [ "$1" = allow ] && [ $rc -eq 0 ]; } && echo "ok   $1  $3 ${H_ARGS}" || { echo "FAIL $1  $3 ${H_ARGS} (rc=$rc)"; fail=1; }; }
  wr allow "$(w 'sleep 60')" "sleep 60"
  wr allow "$(w 'sleep 5m')" "sleep 5m"
  wr allow "$(w 'sleep 40; curl x; sleep 40')" "sleeps add up"
  wr allow "$(w 'gh pr checks 12 --watch --fail-fast')" "gh pr checks --watch"
  wr allow "$(w 'gh pr checks 12 -R a/b --watch > /tmp/x 2>&1')" "gh pr checks --watch to a file, still foreground"
  wr allow "$(w 'gh run watch 99 --exit-status')" "gh run watch"
  wr allow "$(w 'until gh pr checks 3; do sleep 20; done')" "poll loop with a short sleep"
  wr allow "$(w 'gh pr checks 12 --watch --fail-fast > /tmp/x 2>&1' true)" "CI watch in the background"
  wr allow "$(w 'sleep 600' true)" "long sleep in the background"
  wr allow "$(w 'sleep 600 && curl x &')" "detached with a trailing &"
  wr allow "$(w 'sleep 5 && curl x')" "short sleep"
  wr allow "$(w 'for f in a b; do sleep 2; done')" "short sleep in a loop without gh"
  wr allow "$(w 'gh pr checks 12')" "one CI check"
  wr allow "$(w 'git commit -m "stop using gh run watch and sleep 600"')" "words in a commit message"
  wr allow "$(w 'cat > a.md <<EOF
gh run watch 1
sleep 900
EOF')" "words in a heredoc"
done
# heavy checks take a slot (2026-11-04 OOM); words that only mention them do not queue
run heavy "$(b 'npm run verify')" "npm run verify takes a slot"
run heavy "$(b 'npm ci --no-audit')" "npm ci takes a slot"
run heavy "$(b 'cd x && pnpm install --frozen-lockfile')" "pnpm install after cd takes a slot"
run heavy "$(b 'npx tsc --noEmit')" "npx tsc takes a slot"
run heavy "$(b 'pnpm -C packages/app install')" "pnpm -C dir install takes a slot"
run heavy "$(b 'npm --prefix web ci')" "npm --prefix web ci takes a slot"
run heavy "$(b 'REDIS_URL=redis://x/3 npm test')" "env prefix before npm test takes a slot"
run heavy "$(b 'timeout 600 npx vitest run a.test.ts')" "timeout before vitest takes a slot"
run heavy "$(b 'node_modules/.bin/eslint src')" "eslint binary takes a slot"
run heavy "$(b 'docker build -t x .')" "docker build takes a slot"
run heavy "$(b 'npm exec eslint .')" "npm exec eslint takes a slot"
run heavy "$(b 'npm exec -- tsc --noEmit')" "npm exec -- tsc takes a slot"
run heavy "$(b 'pnpm exec vitest run')" "pnpm exec vitest takes a slot"
run allow "$(b 'grep -n vitest package.json')" "grep vitest does not queue"
run allow "$(b 'git commit -m "npm test now passes"')" "a commit message does not queue"
run allow "$(b 'ls node_modules/.bin/tsc')" "ls of a binary does not queue"
# T-14: rm -rf is allowed on scratch only. W is a worktree path that need not exist (realpath of a missing path is itself).
W=/home/claude-agent/work/FounderOS/.claude/worktrees/w1; R=/home/claude-agent/work/FounderOS
bc() { printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$1" "$(jq -Rn --arg c "$2" '$c')"; }
LNK=$(mktemp -u /tmp/tmp.XXXXXXXX); ln -s /etc "$LNK"; trap 'rm -r "$T"; rm -f "$LNK"' EXIT
run allow "$(b 'rm -rf /tmp/x-test-dir')" "rm -rf /tmp/x-test-dir"
run allow "$(b 'rm -rf /tmp/x-$$ /tmp/x-$$.log')" "rm -rf /tmp/x-\$\$"
run allow "$(b 'rm -rf /tmp/bh-client-t*')" "rm -rf a named /tmp glob"
run allow "$(b 'rm -r -f /var/tmp/build-1')" "rm -r -f /var/tmp/<name>"
run allow "$(b 'rm -rf /tmp/x 2>/dev/null || true')" "rm -rf with a redirect"
run allow "$(b "rm -rf $W/node_modules $W/.next")" "rm -rf worktree node_modules and .next"
run allow "$(b "rm -rf $W/packages/app/dist")" "rm -rf a package dist in a worktree"
run allow "$(bc "$W" 'rm -rf node_modules')" "relative node_modules inside a worktree"
run allow "$(b "cd $W && rm -rf node_modules .next")" "cd to a worktree, then rm -rf node_modules"
run allow "$(b "grep -n 'rm -rf /' notes.txt")" "rm -rf inside a quoted grep pattern"
run allow "$(b 'rm -f ~/x.txt')" "rm -f without -r is not this rule"
run allow "$(b 'git commit -m "rm -rf the old cache"')" "rm -rf in a commit message"
run deny  "$(b 'rm -rf ~')" "rm -rf ~"
run deny  "$(b 'rm -rf ~/')" "rm -rf ~/"
run deny  "$(b 'rm -rf /')" "rm -rf /"
run deny  "$(b 'rm -rf --no-preserve-root /')" "rm -rf --no-preserve-root /"
run deny  "$(b 'rm -rf $UNSET/x')" "rm -rf \$UNSET/x"
run deny  "$(b 'rm -rf "$TMPDIR/x"')" "rm -rf on any variable but \$\$"
run deny  "$(b 'rm -rf $(mktemp -d)')" "rm -rf on a command substitution"
run deny  "$(b 'rm -rf `mktemp -d`')" "rm -rf on a backtick substitution"
run deny  "$(b "rm -rf $R")" "rm -rf a repo checkout"
run deny  "$(b "rm -rf $R/src")" "rm -rf a repo subdir"
run deny  "$(b "rm -rf $W")" "rm -rf a whole worktree"
run deny  "$(b "rm -rf $W/src")" "rm -rf worktree source"
run deny  "$(bc "$R" 'rm -rf .claude/worktrees/*/node_modules')" "glob across worktrees"
run deny  "$(b "cd $R && rm -rf src")" "cd to a repo, then rm -rf src"
run deny  "$(b 'rm -rf ~/.npm/_cacache')" "rm -rf the npm cache (use npm cache clean)"
run deny  "$(b 'rm -rf /tmp')" "rm -rf /tmp"
run deny  "$(b 'rm -rf /tmp/')" "rm -rf /tmp/"
run deny  "$(b 'rm -rf /tmp/*')" "rm -rf /tmp/*"
run deny  "$(b 'rm -rf /tmp/claude-1001')" "rm -rf Claude's own tmp root"
run deny  "$(b 'rm -rf /tmp/a/../../etc')" "rm -rf with .."
run deny  "$(b "rm -rf $LNK/")" "rm -rf through a /tmp symlink to /etc"
run deny  "$(b 'rm -r -f /etc')" "rm -r -f /etc"
run deny  "$(b 'rm --recursive --force /opt/x')" "rm --recursive --force"
run deny  "$(b 'rm -Rf /opt/x')" "rm -Rf"
run deny  "$(b '\rm -rf ~')" "\\rm -rf ~"
run deny  "$(b '/bin/rm -rf ~')" "/bin/rm -rf ~"
run deny  "$(b 'FOO=1 rm -rf ~')" "env prefix before rm -rf"
run deny  "$(b 'timeout 30 rm -rf ~')" "timeout before rm -rf"
run deny  "$(b 'rm -rf /tmp/x && rm -rf ~/work/FounderOS')" "second rm -rf in a chain"
run deny  "$(b 'rm -rf /tmp/x
rm -rf ~')" "second rm -rf on a new line"
run deny  "$(b 'find . -name dist -exec rm -rf {} +')" "find -exec rm -rf"
run deny  "$(b 'ls | xargs rm -rf')" "xargs rm -rf"
run deny  "$(b 'bash -c "rm -rf ~"')" "bash -c rm -rf"
run deny  "$(bc "$R" 'rm -rf node_modules')" "relative node_modules in a repo checkout"
run allow "$(b 'cat > clean.sh <<EOF
rm -rf "$D"
EOF
chmod +x clean.sh')" "rm -rf inside a heredoc body is data"
run allow "$(b "cat > c.sh <<'X'
rm -rf ~
X")" "quoted heredoc delimiter"
run allow "$(b 'nice -n 5 rm -rf /tmp/x-build')" "wrapper with args, scratch path"
run allow "$(b "(cd $W && rm -rf node_modules)")" "cd and rm in the same subshell"
run deny  "$(b 'cat <<EOF
x
EOF
rm -rf ~')" "rm -rf after a heredoc ends"
run deny  "$(b 'grep x <<<"$v"; rm -rf ~')" "here-string is not a heredoc"
run deny  "$(b 'timeout -s KILL 30 rm -rf ~')" "timeout with options before rm -rf"
run deny  "$(b 'env -i rm -rf /opt/x')" "env -i before rm -rf"
run deny  "$(bc "$R" "(cd /tmp/x-a); rm -rf src")" "cd inside a subshell does not move the next rm"
run deny  "$(bc "$R" "cd /tmp/x-a || rm -rf src")" "rm after a failed cd runs where it started"
run deny  "$(b "cd /tmp/x-a; cd $R && bash -c 'rm -rf src'")" "bash -c rm -rf inherits the cd"
# T-96: a routine worktree merges only through pr-automerge; a merge named inside quotes is not a merge.
export TOKEN_GUARD_ROUTINE_ROOT="$T/wt"; mkdir -p "$T/wt/r"
rt() { # rt <expect: deny|pass> <command> <label>
  out=$(printf '%s' "$(bc "$T/wt/r" "$2")" | python3 "$H" 2>&1); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] && grep -q 'pr-automerge <n>' <<<"$out" ;; pass) [ $rc -eq 0 ] ;; esac \
    && echo "ok   $1  $3" || { echo "FAIL $1  $3 (rc=$rc)"; fail=1; }
}
rt deny "gh pr merge 5 -R solo-co/solo --squash" "routine: direct merge refused with the pr-automerge advice"
rt deny "cd /tmp && gh pr merge 5" "routine: merge after && refused"
rt deny "gh api -X PUT repos/solo-co/solo/pulls/5/merge" "routine: api merge refused"
rt pass "git commit -m 'docs: say gh pr merge is refused'" "routine: commit message naming a merge passes"
rt pass "grep -n 'gh pr merge' notes.md" "routine: grep for a merge passes"
rt pass "pr-automerge 5 -R solo-co/solo" "routine: pr-automerge passes"
unset TOKEN_GUARD_ROUTINE_ROOT
# T-96 part 2: text that names a merge is not a merge; real merges still get the checks
m="gh pr merge"
run allow "$(b "git commit -m 'docs: why $m is refused'")" "commit message naming a merge: no merge wrapper"
run allow "$(b "cat > n.md <<'EOF'
$m 5
EOF")" "heredoc naming a merge: no merge wrapper"
run wrap  "$(bc "$T/wt-none" "sudo -u x $m 5 -R solo-co/solo --squash")" "merge behind sudo -u still wrapped"
head -c 40000 /dev/urandom | tr -c 'x' '\n' >"$T/shot.png"
run allow "{\"hook_event_name\":\"PreToolUse\",\"tool_name\":\"Read\",\"cwd\":\"$T\",\"tool_input\":{\"file_path\":\"$T/shot.png\"}}" "PNG read is not counted as lines"
export TOKEN_GUARD_ROUTINE_ROOT="$T/wt"
rt deny "bash -c '$m 5 -R solo-co/solo'" "routine: merge inside bash -c refused"
rt deny "x=\$($m 5 -R solo-co/solo)" "routine: merge in a command substitution refused"
unset TOKEN_GUARD_ROUTINE_ROOT
# T-249: a routine session never waits in its own turn: sleep above 60 s, gh run watch and gh pr checks --watch are refused
# there and point at pr-watch; an interactive session (cwd outside the routine root) is untouched.
export TOKEN_GUARD_ROUTINE_ROOT="$T/wt"
rw() { # rw <expect: deny|pass> <command> <label> [cwd]
  out=$(printf '%s' "$(bc "${4:-$T/wt/r}" "$2")" | python3 "$H" 2>&1); rc=$?
  case "$1" in deny) [ $rc -eq 2 ] && grep -q 'pr-watch add <n> -R <repo> --then merge|promote' <<<"$out" ;; pass) [ $rc -eq 0 ] ;; esac \
    && echo "ok   $1  $3" || { echo "FAIL $1  $3 (rc=$rc) $out"; fail=1; }
}
rw deny "sleep 120" "routine: sleep 120 refused"
rw deny "sleep 61" "routine: sleep 61 refused"
rw deny "sleep 2m" "routine: sleep 2m refused"
rw deny "sleep 1h" "routine: sleep 1h refused"
rw deny "sleep 30 30 30" "routine: summed sleeps above 60 refused"
rw deny "sleep infinity" "routine: sleep infinity refused"
rw deny "gh pr checks 5 -R solo-co/solo && sleep 300; gh pr checks 5" "routine: sleep after && refused"
rw deny "while true; do gh pr checks 5 | grep -q pending || break; sleep 90; done" "routine: sleep inside a loop refused"
rw deny "until [ -f done ]; do sleep 100; done" "routine: sleep in an until loop refused"
rw deny "timeout 900 sleep 600" "routine: sleep behind timeout refused"
rw deny "bash -c 'sleep 200'" "routine: sleep inside bash -c refused"
rw deny "gh run watch 123 -R solo-co/solo" "routine: gh run watch refused"
rw deny "gh run watch 123 --exit-status && echo ok" "routine: gh run watch after flags refused"
rw deny "gh pr checks 5 -R solo-co/solo --watch" "routine: gh pr checks --watch refused"
rw deny "gh pr checks --watch 5" "routine: gh pr checks --watch before the number refused"
rw pass "sleep 60" "routine: sleep 60 passes"
rw pass "sleep 5" "routine: sleep 5 passes"
rw pass "sleep 1.5; sleep 30" "routine: short sleeps pass"
rw pass "sleep 0.5m" "routine: sleep 0.5m passes"
rw pass "gh run list -R solo-co/solo" "routine: gh run list passes"
rw pass "gh pr checks 5 -R solo-co/solo" "routine: gh pr checks without --watch passes"
rw pass "pr-watch add 5 -R solo-co/solo --then merge" "routine: pr-watch add passes"
rw pass "git commit -m 'docs: sleep 300 and gh run watch are refused'" "routine: text naming them passes"
rw pass "grep -n 'sleep 300' notes.md" "routine: grep for sleep passes"
rw pass "echo sleep 300" "routine: echo of sleep passes"
rw pass "sleep 600" "interactive: sleep 600 untouched" "$T"
rw pass "gh run watch 123" "interactive: gh run watch untouched" "$T"
rw pass "gh pr checks 5 --watch" "interactive: gh pr checks --watch untouched" "$T"
unset TOKEN_GUARD_ROUTINE_ROOT
# T-154: `tracker block --needs founder` for a key that ~/.config/<project>/*.env already holds is refused
# T-301: judge the parsed commands, not the raw text. Text that only names a command passes; the command itself, alone
# or behind sudo/timeout/env/nohup feeding a heredoc or -c script to a shell, is still refused.
NL=$'\n'
export TOKEN_GUARD_ROUTINE_ROOT="$T/no-routine-wt"   # a TMPDIR under the real routine root must not turn these into routine-merge refusals
for m in "" --pr-only; do
  q allow "$T/tr" "tracker add --project p --notes \"the hook refused gh pr create --title t with no --base\"" "T-301 quoted note naming a PR create passes" $m
  q allow "$T/tr" "tracker add --project p --notes-file - <<'EOF'${NL}note: gh pr create -R $BH --title t${NL}EOF" "T-301 heredoc note naming a PR create passes" $m
  q deny  "$T/tr" "gh pr create --title t --body-file $T/good.md" "T-301 a real PR create without --base is refused" $m
  q deny  "$T/tr" "tracker add --project p --notes 'x' && gh pr create --title t --body-file $T/good.md" "T-301 a real PR create after a tracker add is refused" $m
  q deny  "$T/tr" "sudo -n bash <<'EOF'${NL}gh pr create --title t --body-file $T/good.md${NL}EOF" "T-301 sudo bash heredoc: PR create without --base refused" $m
  q deny  "$T/tr" "timeout 60 bash -c 'gh pr create --title t --body-file $T/good.md'" "T-301 timeout bash -c: PR create without --base refused" $m
  q deny  "$T/tr" "env FOO=1 sh -c \"gh pr create --title t --body-file $T/good.md\"" "T-301 env sh -c: PR create without --base refused" $m
  q deny  "$T/tr" "nohup bash <<EOF${NL}gh pr create --title t --body-file $T/good.md${NL}EOF" "T-301 nohup bash heredoc: PR create without --base refused" $m
  q deny  "$T/tr" "sudo -u x env A=1 timeout -k 5 60 bash -lc 'gh pr create --title t --body-file $T/good.md'" "T-301 stacked wrappers: PR create without --base refused" $m
  q deny  "$T/tr" "bash <<<'gh pr create --title t --body-file $T/good.md'" "T-301 here-string to bash: PR create without --base refused" $m
  q deny  "$T/tr" "sudo bash <<< \"gh pr create --title t --body-file $T/good.md\"" "T-301 sudo bash here-string: PR create without --base refused" $m
  q deny  "$T/tr" "ssh h 'gh pr create --title t --body-file $T/good.md'" "T-301 ssh remote command: PR create without --base refused" $m
  q deny  "$T/tr" "tracker add --project p --notes 'gh pr create --base chore/integration' && gh pr create --title t --body-file $T/good.md" "T-301 a note naming --base does not give the real PR create one" $m
  q deny  "$T/tr" "sudo -i <<'EOF'${NL}gh pr create --title t --body-file $T/good.md${NL}EOF" "T-301 sudo -i heredoc: PR create without --base refused" $m
  q deny  "$T/tr" "sudo -s 'gh pr create --title t --body-file $T/good.md'" "T-301 sudo -s string: PR create without --base refused" $m
  q deny  "$T/tr" "su x <<'EOF'${NL}gh pr create --title t --body-file $T/good.md${NL}EOF" "T-301 su heredoc: PR create without --base refused" $m
  q deny  "$T/tr" "flock /l bash -c 'gh pr create --title t --body-file $T/good.md'" "T-301 flock bash -c: PR create without --base refused" $m
  q deny  "$T/tr" "flock -w 5 /l stdbuf -oL bash -c 'gh pr create --title t --body-file $T/good.md'" "T-301 flock stdbuf bash -c: PR create without --base refused" $m
  q deny  "$T/tr" "tracker add --project p --notes 'see -R someone/scripts' && gh pr create --title t --body-file $T/good.md" "T-301 a -R quoted in a note does not pick the repo" $m
  q allow "$T/tr" "sudo -n bash -c 'gh pr create --base chore/integration --title t --body-file $T/good.md'" "T-301 wrapped PR create with --base passes" $m
done
U2="https://github.com/$SO/pull/9"
q allow "$T" "tracker add --project p --notes 'saw for f in a b; do cat \$f; done and cat src/*.ts'" "T-301 quoted loop and glob text passes"
q allow "$T" "for u in a b; do cat small.txt; done" "T-301 fixed-file cat in a loop passes"
q allow "$T" "for u in a b; do systemctl cat \$u | grep -E '^OnCalendar'; done" "T-301 systemctl cat in a loop passes"
q allow "$T" "cat > notes.md <<'EOF'${NL}for f in a b; do cat \$f; done${NL}EOF" "T-301 loop text inside a heredoc passes"
q allow "$T" "tracker add --project p --notes-file - <<'EOF'${NL}for f in a; do cat \"\$f\"; done${NL}EOF" "T-301 loop text in a tracker heredoc passes"
q allow "$T" "echo 'cat src/*.ts and cat src/app/(admin)/[id]/page.tsx'" "T-301 quoted glob and bracket cat text passes"
q deny  "$T" "for f in a b; do cat \"\$f\"; done" "T-301 cat over the loop variable refused"
q deny  "$T" "for f in a b; do echo \$f; cat \${f}; done" "T-301 cat over \${loop variable} refused"
q deny  "$T" "ls | while read -r f; do cat \"\$f\"; done" "T-301 cat over the piped list refused"
q deny  "$T" "while IFS= read -r f; do sudo cat \$f; done < list" "T-301 sudo cat over the while-read variable refused"
q deny  "$T" "sudo -n bash <<'EOF'${NL}for f in a b; do cat \$f; done${NL}EOF" "T-301 sudo bash heredoc: cat over the loop variable refused"
q deny  "$T" "timeout 5 bash -c 'for f in *.md; do cat \"\$f\"; done'" "T-301 timeout bash -c: cat over the loop variable refused"
q deny  "$T" "nohup sh -c 'find . | while read f; do cat \$f; done'" "T-301 nohup sh -c: cat over the piped list refused"
q allow "$T" "sudo -n bash -c 'for f in a b; do cat small.txt; done'" "T-301 wrapped fixed-file cat in a loop passes"
q deny  "$T" "ls | xargs -n1 sh -c 'cat \"\$0\"'" "T-301 xargs handing cat to a shell still refused"
q deny  "$T" "nice xargs cat < list" "T-301 nice xargs cat still refused"
q deny  "$T" "bash <<<'for f in *; do cat \$f; done'" "T-301 here-string loop: cat over the loop variable refused"
q deny  "$T" "for f in a b; do sudo sh -c \"cat \$f\"; done" "T-301 cat over the loop variable in a sh -c refused"
q deny  "$T" "for f in a b; do cat < \"\$f\"; done" "T-301 cat < \$f in a loop refused"
q deny  "$T" "su x -c 'for f in *; do cat \$f; done'" "T-301 su -c: cat over the loop variable refused"
q deny  "$T" "ssh h <<'EOF'${NL}for f in *; do cat \$f; done${NL}EOF" "T-301 ssh heredoc: cat over the loop variable refused"
q deny  "$T" "sudo -s <<'EOF'${NL}for f in *; do cat \$f; done${NL}EOF" "T-301 sudo -s heredoc: cat over the loop variable refused"
q deny  "$T" "flock /l bash -c 'for f in *; do cat \$f; done'" "T-301 flock bash -c: cat over the loop variable refused"
q deny  "$T" "sudo xargs cat < list" "T-301 sudo xargs cat still refused"
q deny  "$T" "find . -name '*.ts' -exec cat {} +" "T-301 -exec cat + still refused"
# T-301 B: a merge is checked against the repo it names (its own -R/--repo or URL), not the cwd remote
two() { printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$T/tr" "$(jq -Rn --arg c "$1" '$c')" | python3 "$H"; }
o=$(two "gh pr merge 2 --squash && gh pr merge 3 -R $SO --squash")
grep -q -- "view 2 -R $BH --json" <<<"$o" && grep -q -- "view 3 -R $SO --json" <<<"$o" && ! grep -q -- "view 3 -R $BH" <<<"$o" \
  && echo "ok   T-301 two merges: each checked against its own repo" || { echo "FAIL T-301 two-repo merge wrap: $o"; fail=1; }
o=$(two "gh pr merge 3 --repo $SO --squash")
grep -q -- "view 3 -R $SO --json" <<<"$o" && ! grep -q -- "-R $BH" <<<"$o" \
  && echo "ok   T-301 --repo names the repo checked" || { echo "FAIL T-301 --repo merge wrap: $o"; fail=1; }
o=$(two "gh pr merge $U2 --squash")
grep -q -- "view $U2 --json" <<<"$o" && ! grep -q -- "-R $BH" <<<"$o" \
  && echo "ok   T-301 a PR URL is checked against its own repo, not the cwd remote" || { echo "FAIL T-301 URL merge wrap: $o"; fail=1; }
out=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$T/tr" \
  "$(jq -Rn --arg c "gh pr merge 9 --squash && gh pr merge 3 -R someone/scripts --squash" '$c')" | FAKE_BASE=beta PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>/dev/null); rc=$?
[ $rc -eq 2 ] && echo "ok   T-301 laptop: a second merge in another repo does not hide the first" || { echo "FAIL T-301 laptop two-repo merge (rc=$rc $out)"; fail=1; }
out=$(printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$T/tr" \
  "$(jq -Rn --arg c "gh pr merge 3 -R someone/scripts --squash && gh pr merge 9 --squash" '$c')" | FAKE_BASE=chore/integration PATH="$T/bin:$PATH" python3 "$H" --pr-only 2>/dev/null); rc=$?
[ $rc -eq 0 ] && [ -z "$out" ] && echo "ok   T-301 laptop: each merge checked against its own repo (both fine)" || { echo "FAIL T-301 laptop two-repo merge ok (rc=$rc $out)"; fail=1; }
unset TOKEN_GUARD_ROUTINE_ROOT
mkdir -p "$T/cfg/bachelorhouse"; : >"$T/cfg/bachelorhouse/razorpay-test.env"
cb() { printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"%s","tool_input":{"command":%s}}' "$1" "$(jq -Rn --arg c "$2" '$c')"; }
run deny "$(cb /tmp "tracker block --project bh-morning T-9 'need the Razorpay test keys' --needs founder --why secret")" "tracker block: saved key named by service"
run deny "$(cb /tmp "tracker --project bh-client block T-9 'payment keys missing' --needs founder")" "tracker block: project from --project"
run deny "$(cb /x/wt/bh-client-t9 "tracker block T-9 'no API key for payments' --needs founder --why access")" "tracker block: project from the cwd"
run allow "$(cb /tmp "tracker block --project bh-morning T-9 'RAZORPAY_WEBHOOK_SECRET is not in ~/.config/bachelorhouse/razorpay-test.env' --needs founder --why secret")" "tracker block: cites the path it checked"
run allow "$(cb /tmp "tracker block --project oplify-api T-9 'need the Stripe key' --needs founder --why secret")" "tracker block: a key nobody saved"
run allow "$(cb /tmp "tracker block --project bh-morning T-9 'pick a price for the plan' --needs founder --why money")" "tracker block: not about a key"
run allow "$(cb /tmp "tracker block --project bh-morning T-9 'Razorpay keys for the vendor' --needs stakeholder")" "tracker block: a stakeholder ask is not the founder's"
out=$(printf '%s' "$(cb /tmp "tracker block --project bh-morning T-9 'need Razorpay keys' --needs founder")" | python3 "$H" 2>&1 >/dev/null)
grep -q "razorpay-test.env" <<<"$out" && grep -q "never asked for again" <<<"$out" && echo "ok   deny  tracker block message names the file" || { echo "FAIL tracker block message: $out"; fail=1; }
exit $fail
