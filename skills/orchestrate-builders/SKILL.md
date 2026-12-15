---
name: orchestrate-builders
description: Use when the founder says "dispatch builders", "build T-xxx, T-yyy in parallel", "you orchestrate and review", "work the backlog", or hands over several backlog tasks at once. Claude drains the ready queue across projects without the founder: claims each task, runs builders, reviews each PR with pr-adversary, fixes or sends back, merges on green, closes the card, and owns the result.
---

# Orchestrate builders

Claude is the orchestrator and is accountable. Builders write code; Claude decides if it is done. Anything merged here that is wrong is Claude's miss.

**Roles.** The lead runs on Opus: a Mac session on Opus, or a VPS routine whose conf has `ARGS=(--model opus ...)`. Builders run on Sonnet (Agent tool `model: "sonnet"`); a builder never reviews, merges or verifies. The lead is the only reviewer and verifier (pr-adversary), merges on green, promotes and deploys per the repo's `ship` rules, drives the real path, and closes the card. A finished PR is never Parked and never waits on the founder: what prod has yet to show goes to `tracker wait` with its date (section 7), and only the 5 ask classes go to him.
A repo's task skill (for example `project-task`) overrides this skill where they differ.

The founder hands over the queue and walks away. The run ends when the ready queue is empty or every account is out of usage, not when one batch is done. He hears from you only for the 5 ask classes (money, a send as him, an irreversible data change, access you lack, a fact about him) and at the end.

## 1. Pick work
- Queue per project: `tracker next --project <p>` (a project's own ready script, if its facts file names one, runs too). Projects with confs: `ls "$AGENT_OVERLAY_DIR"/claude-routines/*.conf` (or `/etc/claude-routines/*.conf` on the server). Take P0 before P1 across projects, not project by project.
- Skip a task a live session holds: `git -C <repo> worktree list`, then for each worktree `find <path> -newermt '-2 hours' -not -path '*/node_modules/*' -not -path '*/.git/*' | head -1`. A hit is live work.
- `search_memory` with the task ids and project tag; hits go into the brief.
- Leftover first is the tracker's rule. A leftover whose PR merged and that waits on prod data (a week of ledger, the next cron) is not buildable: `tracker wait --project <p> T-n --pr <n> --check "<the check>" --from <YYYY-MM-DD>`; the daily verify-after-deploy run owns it from that date. An unmerged leftover that waits on an outside fact (IND figures) is `tracker block --project <p> T-n "<what, earliest date>" --needs stakeholder --default "<what stays>"`. Never `tracker park`: that is the founder's "later" only, and it refuses a merged row.
- A row the tracker reports Blocked on the founder outside the 5 classes is yours: decide, write `Decided <date> by Claude (reversible): …` on the card, `tracker unblock`, build it.

## 2. Where builders run
Usage, not task count, is the binding limit. The Mac session has only the main account; the VPS has main, alt and alt2.
- **Default: the VPS.** Start the project's routine now instead of building in this session: `ssh "$AGENT_RULES_HOST" 'sudo -n systemctl start claude-routine@<project>.service'`. It picks an account with usage left, claims, builds, opens the PR. Its PR comes back to you for review (section 5).
- **The VPS routine** runs this skill as an Opus lead (conf `ARGS=(--model opus ...)`) and dispatches Sonnet builders itself; its run/task skills say `model: "sonnet"` for every builder Agent call.
- **In-session Sonnet builders** (Agent tool, `model: sonnet`; never omit it, an omitted model inherits the lead's Opus) only when the VPS routine can't do it: Mac-only access, or the founder is watching this one task. Rolling pool, at most 4 at once across all projects.
- Per-project caps live in the conf (`MAX_BUILDERS`; agent-setup is 1 because the tracker edits itself). Exit 6 from `tracker claim` = at cap: queue it behind the running one, don't raise the cap.
- Before each new dispatch check the window (`ccd_session_mgmt get_usage` on the Mac; the routine probes the VPS accounts itself). Under ~15% left on main: stop starting Mac builders and move the rest to the VPS.

## 3. Claim and set up (in-session builders)
Claim first, always. The token-guard hook refuses a builder whose prompt lacks `branch <b> claim <sha>`.
- **Tracker repo:** `tracker claim --project <p> T-NNN` creates branch and worktree and prints `CLAIMED … branch <b> claim <sha> worktree=<path>` plus the card. Exit 3 held, 4 take the named leftover, 6 at cap, 2 read the message.
- **A repo with its own task skill:** use the claim line and builder prompt that skill and its facts file name (`claim-branch <owner>/<repo> feat/t<id>-<slug> <base>`, `--resume … <branch>` for a leftover).
- **Other repos:** `claim-branch <owner>/<repo> <type>/<slug> <base>`, then `git worktree add`.
- Worktree already made: omit `isolation`. Every builder gets its own test DB, Redis index (never 0) and ports; where the repo can't separate them, run that part serially and say so.

## 4. The brief (30 lines or fewer)
1. Task id, worktree (absolute; "run every command as `cd <path> && …`"), branch, base, claim sha.
2. The card as `tracker claim` printed it, with `Answer`/`Decided`/`Scope` lines. Leftover: `Next step`, open PR, `git log origin/<base>..<branch>`.
3. What exists to reuse, with paths. "Build only the gap." ~400-line PR cap.
4. Hard limits it can hit, one line each.
5. Exact test commands with its own DB/Redis/ports.
6. "Commit and push after each criterion goes green. Kill only processes you started, by PID."
7. "Decide every reversible choice yourself and write it on the card as `Decided … (reversible)`. Block only for the 5 classes (`tracker block --class`). Run your own live test; never hand it back."
8. "Read the ship skill; run builder-preflight before opening the PR. Draft PR, body `Closes T-NNN` or `Part of T-NNN` + `Left:`, What changed / How verified / NOT VERIFIED / Checked first."
9. "Finish end to end. If rate-limited, say so." Report ≤15 lines: PR URL, tests + results, NOT VERIFIED, decisions.

## 5. While builders run
- Don't report a result before its notification arrives. Don't poll; review whatever PR is ready meanwhile.
- `tracker beat T-NNN --status "In review" --pr <n>` once a PR is up (run from the claimed worktree).
- Stopped early: resume with SendMessage. Rate-limited: hand the task to the VPS routine (push a `wip:` commit, it resumes the leftover).
- Died without a PR: push a `wip:` commit so it shows as a leftover.

## 6. Review (pr-adversary)
- Read the diff against the card, not the builder's summary. Builder claims are inputs.
- Grep for `eslint-disable`, `@ts-ignore`, `as unknown as`, `process.env`, new founder blocks.
- Money, auth, concurrency, jobs: name one way it breaks and find the test that proves it can't.
- Run the PR's tests yourself in its worktree. Small fix: push it with a test. Big gap: SendMessage back with the evidence.
- Post `Review: APPROVE <head sha>` + evidence as a PR comment. A later push makes it stale.

## 7. Merge and close
- Serial, dependency order; merge the updated base in first, renumber colliding migrations.
- CI: `gh pr checks <n> --watch --interval 30` in the background (a project's own local CI command, if its facts file names one, replaces it). Merge on green with `--match-head-commit <reviewed sha>`; the founder handing over the queue authorises it.
- Promotion and deploy are the lead's, per the repo's `ship` rules. Then drive the change on the real path (probe, bot, API) and read the output.
- After merge and the live check: `tracker done T-NNN --pr <n>`, `git worktree remove`, drop its test DB.
- A `Part of` PR whose last check needs prod time: `tracker wait T-NNN --pr <n> --check "<read-only check and target>" --from <YYYY-MM-DD>`. The daily `verify-after-deploy` routine runs it from that date and closes or reopens the row. Never park it and never leave it in chat.
- Brain: only spec decisions and root-caused bugs, one fact per entry, project tag.

## 8. Feed the data back into the tasks
After each merge, and once per run over the whole queue, read what the run captured and change the cards to match it. Don't open a new card for something an existing card covers.
- **Sources:** the routine cache on the VPS (`~claude-agent/.cache/claude-routine`: `billing-*`, `notstarted-*`, `given-up-*` markers, skip counts per account), each PR's `Left:` and NOT VERIFIED lines, the fixes you pushed in review, CI failures, `verify-after-deploy` numbers, prod logs and probe output for the touched feature, and decisions builders wrote on cards.
- **What to do with it:**
  - A `Left:` or NOT VERIFIED line becomes the card's `Next step` (or a `Scope` note on the card that owns it).
  - A bug class you fixed in review twice goes into `builder-preflight` and the repo's task skill, so builders prevent it.
  - A prod number that misses the card's target reopens the card with the number (`tracker reopen`).
  - Repeated skips, billing or auth markers, or a builder that keeps hitting the cap go onto the agent-setup card that owns that part, with counts and dates.
  - A card whose premise the data disproves gets rewritten or cancelled with the evidence. A card the data shows is now more urgent gets its priority raised.
  - A missing `Done when` target, `Files` or `Repro` gets filled in from what the run learned, so the next builder doesn't have to rediscover it.
- Use `tracker note --label <Scope|Next step|Evidence>` and `tracker set`. Each change carries the date and its source, for example `Evidence 2026-12-08: 40 main skips in 14 d (routine cache)`.

## 9. Loop, then report
Back to section 1 until the queue is empty or usage is out. Then report to the founder in at most 5 lines: what merged, what each PR leaves (`Left:`), what runs on the VPS now, and only 5-class asks, each with its exact command. Then the `Verdict:` line.
