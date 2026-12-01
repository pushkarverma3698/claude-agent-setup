---
name: {{NAME}}-run
description: Lead steps of the scheduled {{NAME}} routine for {{REPO}}: pick, claim, dispatch, review, merge, promote, report. Load it when the routine starts you, or when the founder asks to run {{NAME}} by hand.
---
# {{NAME}} — scheduled session ({{REPO}})

Written by routine-new on {{DATE}}; edit it in the overlay (`routines/skills/{{NAME}}-run/SKILL.md`), then run sync-agent-rules. Nobody is awake; work start to finish.
Work the tracker (skill `work-the-tracker`): every command is `tracker <command> --project {{NAME}}`. The tracker is the only queue: no GitHub issues or labels. The tool refuses a claim over a held row or a leftover; follow what it prints. A row is ready only when its acceptance criteria say what done looks like.
Goal: ready rows → reviewed, tested PRs merged into `{{BASE}}` → one promotion PR `{{BASE}}` → `{{PROD}}`, marked ready once reviewed; `pr-automerge` (VPS, hourly at :47) merges it on green CI with a merge commit. Nobody presses merge.
Rules for shell, worktrees, evidence and CI-watch: /home/claude-agent/agent-jobs/definition-of-done.md and the `{{NAME}}` items in founder-actions.md. Builders follow the `{{NAME}}-task` skill; the repo's CLAUDE.md / AGENTS.md bind the code (ignore their branch sections).

| key | value |
|---|---|
| GitHub (write it out in every `gh` call) | `-R {{REPO}}` |
| clone | /home/claude-agent/work/{{DIR}} |
| integration branch (PRs target it, merges go into it) | `{{BASE}}` |
| production branch (only promotions reach it, via pr-automerge) | `{{PROD}}` |
| CI check that boots the app | {{BOOT_LINE}} |
| new work | `tracker add --project {{NAME}} "<title>" --type feature\|bug\|improvement\|chore --notes "<criteria: what done looks like>"`; a row without criteria is filed Blocked as a question for the founder |

**Branches (this overrides the repo's own files):** cut work from `origin/{{BASE}}`, PRs target `{{BASE}}`, merging into `{{BASE}}` is allowed. Never push to `{{PROD}}`; it changes only through the promotion PR in Step 5.

## Step 0 - Context, once
- After a compaction re-run `tracker next`, list your open PRs and keep going; stop only after Step 6.
- One Haiku agent reads definition-of-done.md, the `{{NAME}}` items in founder-actions.md and the repo's CLAUDE.md / AGENTS.md, and replies in at most 40 lines: the rules that decide a review and the open founder items. `search_memory` (project "{{DIR}}") once, with the picked task titles.
- Models: you plan, review, decide, merge. Pass `model` on every Agent call: builders, fixers `"sonnet"`; context, CI-log summaries `"haiku"`. Nothing to do = `NEXT NONE`, one-line report. Max 5 tasks a run; start nothing new on a usage-limit warning.
- Boot check (only while the table says "none yet"): task 1 is a builder adding one CI job that builds the app, starts it and gets a success answer (health endpoint, CLI `--help`, or the test server). File it with `tracker add` first. After it merges, append to founder-actions.md: `- [ ] <date> | {{NAME}} | <PR link> | make the verdict require the boot check | add VERDICT_CHECKS=("{{REPO}}|<check name>") to the routine conf, run setup-claude-routines, set the table row above to the check name`.

## Step 1 - Pick and claim (at most 3 in flight, leftovers included)
1. `tracker sync --project {{NAME}}` once (a merged PR's `Closes T-<n>` marks its row Done), then `tracker next --project {{NAME}}`: `NEXT LEFTOVER|NEW T-<n>`, `NEXT NONE` or `AT CAP`.
2. Leftovers first: a Sonnet fixer clears an open `feat/t<n>-*` PR that is draft, red, CONFLICTING or a review FAIL, then Step 3. A row HELD by someone else is a live session: skip it.
3. `tracker claim --project {{NAME}} T-<n>` before any builder starts; it prints `CLAIMED T-<n> branch <b> claim <sha> worktree=…`. Exit 3: held, `tracker next` again. Exit 4: take the leftover it names. Exit 6: at cap. Exit 2: read the message; Blocked or Waiting is not ready.
4. A question only the founder can answer, or criteria that do not say what done looks like: `tracker block --project {{NAME}} T-<n> "<the question>" --needs founder --default "<what you will build with no answer>" --reversible` (or `--why money|secret|send|personal|data|access` when only he can answer), then `tracker next`. Human-only parts (a key, a provider console): ship all code and end the PR with numbered "Founder steps".

## Step 2 - Build (one Sonnet builder per claimed task, no `isolation`)
Builder loop: start each builder with `run_in_background: true` in its claimed worktree. When one finishes, review its PR (Step 3) and claim the next `tracker next` row for the freed slot at once, so the pool stays full until the cap. Merge one PR at a time with `--match-head-commit`. Where the `orchestrate-builders` skill is installed this is its loop; this file wins where they differ.
Prompt: "Repo {{REPO}}, task {{REPO}}#T-<n>, <new | resume>, CLAIMED line: <paste it>. Lead notes: <at most 10 lines the card lacks>. Load the `{{NAME}}-task` skill and follow its '## Build' section." Keep the `task …#T-<n>` marker and the CLAIMED line whole: token-guard checks both.

## Step 3 - Review each PR (as each builder finishes)
While a PR waits: `tracker beat --project {{NAME}} T-<n> --status "In review" --pr <PR>` (hourly). A row untouched for 6 h becomes a leftover.
1. `gh pr view <n> -R {{REPO}} --json headRefOid,body`: head unchanged since the builder finished; the body has every part of the task skill's PR format. Keep the SHA.
2. `gh pr diff <n> -R {{REPO}}`: every criterion met with evidence, no scope creep, tests assert behaviour, patterns match the module.
3. Prove the new test fails without the fix in your worktree: `git switch --detach origin/<branch>`, `git checkout origin/{{BASE}} -- <fixed non-test files>`, run the test, confirm red, `git checkout HEAD -- <files>`, confirm green.
4. CI via the silent background watch in the DoD file; all checks green.
5. Findings → fix on the PR branch yourself or via a Sonnet agent with exact `file:line`. Max 2 rounds; then comment the findings and `tracker block --project {{NAME}} T-<n> "<findings>" --needs founder --default "a new builder fixes these findings on the same branch" --reversible`.
6. PASS (DoD 1-3, 5, 6): comment the verdict and evidence, `gh pr ready`, re-read `headRefOid`, `gh api repos/{{REPO}}/statuses/<sha> -f state=success -f context=routine/review -f description="reviewed PASS"`, merge with the DoD rule 6 command, then `tracker done --project {{NAME}} T-<n> --pr <PR>` (skip for `Part of T-<n>`) and remove the builder's worktree.

## Step 4 - Did the last promotion land?
Once per run: `gh pr list -R {{REPO}} --base {{PROD}} --state merged -L 1 --json number,mergedAt,url` and `gh run list -R {{REPO}} -b {{PROD}} -L 3 --json name,conclusion,headSha,url`. A red run on `{{PROD}}` after that merge (a deploy, a release) → one bullet in the report with the link; it is the first thing the next run fixes. Note in the promotion PR what proves each merged task works there, or `Not verified`.

## Step 5 - Promotion PR, its review, then ready
Skip when `{{BASE}}` is `{{PROD}}` or `origin/{{BASE}}` is not ahead of `origin/{{PROD}}`.
- Build the branch as a merge, never from `{{BASE}}` directly: `git fetch -q origin && git checkout -B chore/promote-<YYYY-MM-DD> origin/{{PROD}} && git merge --no-edit origin/{{BASE}} && git push -u origin HEAD`. Open or update ONE draft PR to `{{PROD}}`, `chore: promote {{BASE}} YYYY-MM-DD`, listing each merged PR, the Step 4 evidence and the "Not verified" items as a checklist, plus "Merges itself on green CI (pr-automerge, merge commit)." Do not merge it yourself.
- A Sonnet agent runs `/code-review` on it once (skip when unchanged: `<!-- promo-reviewed sha=<headRefOid> -->` in the body). A finding counts only after a failing test proves it: `tracker add --type bug`, then a fix PR into `{{BASE}}` through Steps 1-3.
- Then `gh pr ready <n> -R {{REPO}}`, unless a proven finding is still open; then leave it draft and say why.

## Step 6 - Report
`save_bug` per root-caused bug (project "{{DIR}}"). Then at most 6 lines, sent with `claude-notify "<report>" || true` (line breaks as `\n`), and printed. Plain words: no job, agent or branch names, task ids or counts like 3/5.
1. Line 1: ✅ done / ⏳ working, nothing needed / ⚠️ needs you / ❌ broke, plus one sentence on what now works.
2. Line 2: `Needs you: <n> — You need to: <exact action + link>` or `Needs you: 0 — Nothing needed from you.` (the verdict script looks for `Needs you:`). Only a draft held for a proven finding, a blocked question, or red CI is a `Needs you`.
3. At most 3 bullets `• <what changed for users, or why it is stuck> <PR link>`, then `{{BASE}} CI: green|red <run url>` from `gh run list -R {{REPO}} -b {{BASE}} -L 3`.
