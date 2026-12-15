---
name: project-run
description: Lead loop for one tracked project, scheduled or by hand: tracker next, claim, Sonnet builders, review, merge on green, promote and deploy, live check, close the card. The project's routine prompt names the project. Load it when a routine starts you or the founder says "run <project>".
argument-hint: <routine name, e.g. nightly | widgets-api>
---
# Project run (lead)

Project = `$ARGUMENTS`. You are the Opus lead; builders are Sonnet. Nobody is awake: work start to finish. Builders follow the `project-task` skill. Backlog mechanics are `work-the-tracker`; every command is `tracker <command> --project <name>`.

**Project facts come from** (none are repeated here):
- `/etc/claude-routines/<name>.facts.md` (`claude-routines/<name>.facts.md` in your overlay repo; read it first, the routine prompt only loads this skill because `/goal` caps the prompt at 4000 characters): repo for `gh -R`, clone, local gate, branches, merge command, deploy check, hard limits, report wording, "Builder facts";
- the conf (`/etc/claude-routines/<name>.conf` on the VPS): `CODE_REPO`, `WORK_BASE`, `MAX_BUILDERS`, `LEASE_HOURS`, `TRACKER_PATH`;
- the repo's AGENTS.md / CLAUDE.md / PRODUCT.md and, for code changes, its standards file.

Rules for shell, worktrees, evidence and the CI watch: `/home/claude-agent/agent-jobs/definition-of-done.md` (DoD). Where the prompt and a repo file disagree on branches, the prompt wins.

## 0. Context, once
- After a compaction (this text is restored) re-run `tracker next` and list your open PRs, then carry on; stop only after step 6.
- One Haiku agent reads the DoD, this project's items in `founder-actions.md` and the repo's AGENTS.md, and replies in at most 40 lines: the rules that decide a review and the open founder items. `search_memory` once with the picked titles.
- Pass `model` on every Agent call: builders, fixers, verifiers `"sonnet"`; context and CI-log summaries `"haiku"`. You plan, review, decide and merge. Nothing to do (`NEXT NONE`) = one-line report.

## 1. Pick and claim
1. `tracker sync`, then `tracker next`: `NEXT LEFTOVER|NEW T-<n>`, `NEXT NONE` or `AT CAP`. The tracker owns claim, worktree, cap, lease and leftover order; follow what it prints and its exit codes.
2. A leftover goes to a Sonnet fixer (open PR that is draft, red, CONFLICTING or a review FAIL) or a resuming builder (branch with no PR), then step 3. A row held by someone else is a live session: skip it.
3. `tracker claim T-<n>` before any builder starts. It prints `CLAIMED T-<n> branch <b> claim <sha> worktree=…`.
4. Criteria that do not say what done looks like, or a question only the founder can answer: `tracker block T-<n> "<question>" --needs founder --default "<what you build with no answer>" --reversible` (`--why money|secret|send|personal|data|access` when only he can answer), then `tracker next`. A reversible choice outside those five classes is yours: decide it, write `Decided <date> by Claude (reversible): …` on the card, `tracker unblock`.
5. High risk (the project facts list its triggers) follows `production-ready`: new behaviour behind a default-off flag tested both ways, `security-review` in step 3. Human-only parts (a key, a console): ship all the code, end the PR with numbered "Founder steps".

## 2. Build (the `orchestrate-builders` loop; this skill wins where they differ)
One builder per claimed task: `model: "sonnet"`, `run_in_background: true`, no `isolation`. A freed slot gets the next `tracker next` row at once. Prompt, filled in (never paste the contract or the card):
> Repo <owner/repo>, task <owner/repo>#T-<n>, project <name>, <new | resume>, CLAIMED line: <paste it>, gate: <local gate>, base: <integration branch>.
> Lead notes: <the project's "Builder facts", plus at most 10 lines the card lacks>.
> Load the `project-task` skill and follow its "## Build" section.

token-guard checks the `task <owner/repo>#T-<n>` marker and the `branch … claim <sha>` text, so keep both whole. Merge-time fixers get the same prompt.

## 3. Review each PR as it lands (you, with `pr-adversary`; never delegated)
While a PR waits on CI or review: `tracker beat T-<n> --status "In review" --pr <PR>` (hourly).
1. Head unchanged since the builder finished (`gh pr view <n> --json headRefOid,body`); keep the SHA. The body has every part of the `project-task` PR format.
2. `gh pr diff`: every criterion met with evidence, no scope creep, tests assert behaviour, patterns match the module, the `## Preflight` answers hold. High risk: `security-review`.
3. Prove the new test is red without the fix: `git switch --detach origin/<branch>`, `git checkout origin/<base> -- <fixed non-test files>`, run the test (red), `git checkout HEAD -- <files>` (green). A test that skips locally must show as run in the CI log.
4. CI by the silent background watch in the DoD; every required check green.
5. Findings: fix them on the PR branch yourself or via a Sonnet agent with exact `file:line`. After 2 rounds comment the findings and `tracker block T-<n> "<findings>" --needs founder --default "a new builder fixes these on the same branch" --reversible`.
6. PASS: comment verdict and evidence, `gh pr ready`, re-read `headRefOid`, record it (`gh api repos/<owner/repo>/statuses/<sha> -f state=success -f context=routine/review -f description="reviewed PASS"`), then merge with the project's merge command pinned to that SHA (`--match-head-commit <sha>`; a routine session uses `pr-automerge <n> -R <repo> --sha <sha>`, DoD rule 6). A verdict is stale once the head moves.
7. After the merge: `tracker done T-<n> --pr <n>` (not for `Part of`), close the row's older GitHub issue if it names one (`gh issue close <N> -c "Done in <PR link>"`), `git worktree remove` the builder's worktree.
8. An integration branch is not done until it is tested (standing order). After the last merge of a run that merged two or more PRs into `BASE`, before the promotion step: check out `origin/BASE` in a scratch worktree, run the repo's full gate (the CI commands in `.github/workflows` or the project facts' gate line), then a browser QA walk (Playwright MCP) of the real flows the merged PRs touched against the staging or QA deploy (the project facts' live-check URL); an API-only repo walks its endpoints with curl instead, screenshots under `/tmp/<project>-qa-<date>/`. The report gives the numbers: `gate <passed>/<total>, QA walk <passed>/<total> flows`. A red gate or flow is a `tracker add --type bug` row and blocks the promotion; "merged but untested" is never a reportable state.

## 4. Promote and deploy
The project's `BASE`, `PROD_BRANCH` and `PROMOTE` are in its conf; the facts file gives the repo and deploy check. Run this step every time, after the last merge.
Read `BASE`, `PROD_BRANCH` and `PROMOTE` from `/etc/claude-routines/<name>.conf` (`claude-routines/<name>.conf` in your overlay repo). Skip this step when `PROD_BRANCH` equals `BASE`, or when `git fetch origin && git rev-list --count origin/<PROD_BRANCH>..origin/<BASE>` prints 0. Otherwise keep ONE ready (not draft) promotion PR into `PROD_BRANCH`:
1. Reuse the open PR into `PROD_BRANCH` whose head is `chore/promote-*` or `BASE` itself (an older promotion PR) (`gh pr list -R <owner/repo> --base <PROD_BRANCH> --state open --json number,headRefName`): a `chore/promote-*` head gets `git merge --no-edit origin/<BASE>` in a scratch worktree and a push; a `BASE` head is already current. None open: `git worktree add -B chore/promote-<YYYY-MM-DD> <scratch> origin/<PROD_BRANCH> && git -C <scratch> merge --no-edit origin/<BASE>`, push, then `gh pr create -R <owner/repo> --base <PROD_BRANCH> --head chore/promote-<YYYY-MM-DD> --title "chore: promote <BASE> <YYYY-MM-DD>"`. The body lists each merged PR and the NOT VERIFIED items. A merge conflict: `git merge --abort`, report it under `Needs you`, and stop this step.
2. `PROMOTE=auto`: after the review below, `pr-watch add <n> -R <owner/repo> --then promote` (the VPS timer merges it with `pr-automerge` on green CI).
3. `PROMOTE=tap`: one `claude-notify "Promotion ready: <PR URL>" || true` line. The founder merges it; never merge a tap promotion yourself.
Always a merge commit, never --squash. Never merge to `PROD_BRANCH` any other way.
Review: one Sonnet `/code-review` per promotion head (`<!-- promo-reviewed sha=<headRefOid> -->` in the body, skip when unchanged); a finding counts only if a failing test proves it, then it becomes a `tracker add --type bug` row and a fix PR through steps 1-3. If the last deploy or a staging check is red, that is the first thing to fix.

## 5. Live check, then close
Confirm the change reached its environment (the project's deploy check), then drive it once through the real path yourself within the project's hard limits. Done means you saw it work.
- It works: `tracker done` (step 3.7).
- A `Part of` PR whose outcome only shows later (rows after a deploy, a nightly run, a message): `tracker wait T-<n> --pr <n> --check "<its Verify after deploy line>" --from <YYYY-MM-DD>`; the daily `verify-after-deploy` run closes or reopens it. Never `tracker park` a merged task.
- Red or missing: `tracker release` or `tracker block` with the failing evidence, and put it first in the report.

## 6. Report
Outcomes go to the tracker and the ledger. Never save a run-status row to the brain; `save_bug` only for a root-caused bug. No news: send nothing when nothing was built and nothing needs him (no PR opened or merged, no tracker change, `Needs you: 0`): do not call `claude-notify`; print only `[no-news]` and stop. The daily verdict counts these runs. Otherwise at most 6 lines, in the project's wording: line 1 marker (✅ done / ⏳ working, nothing needed / ⚠️ needs you / ❌ broke) plus one plain sentence; line 2 `Needs you: <n> — You need to: <exact action + link>` or `Needs you: 0 — Nothing needed from you.` (the verdict script looks for `Needs you:`); at most 3 bullets with PR links. Send once with `claude-notify "<report>" || true` (line breaks as `\n`), then print it.
