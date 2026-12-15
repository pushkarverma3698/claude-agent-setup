---
name: ship
description: How a code change ships here. Covers depth by risk, claiming the task, branch and worktree, tests, the PR body, merge rights, promotion to main, the deploy check and evidence. Read it before the first commit, push, PR, merge or promotion in any repo. Not needed for questions, reads or drafts.
---

# Shipping a change

A repo's own AGENTS.md / CLAUDE.md, its job file and its CI override anything here.

## 1. Pick the depth by risk, not size
Say which depth you picked in one line.
- **Full** if the change touches any of these:
  - money or billing
  - auth, sessions or tenant isolation
  - secrets or encryption
  - schema, migrations or existing prod data
  - webhooks, third-party APIs or cross-repo contracts
  - concurrency, queues, cron, retries or time
  - deploy, CI or infra
  - anything that sends or acts as the founder

  Full also follows `production-ready` and gets one independent verification. Follow-up fixes re-run the tests; they don't get a second audit.
- **Lite** for everything else. Move up to Full as soon as the change hits a Full trigger.
- Docs, comments, local scripts and config values need no process. Make the edit, check it, report.

## 2. Claim the task, then branch
- Check that nobody else holds it:
  - Read the open PRs and live branches in the session brief.
  - Run `git -C <repo> worktree list`. A worktree with a file changed in the last 2 hours (`find <path> -newermt '-2 hours' -not -path '*/node_modules/*' -not -path '*/.git/*' | head -1`) is a live session, even with nothing pushed. Leave its task alone.
- Claim it, then work in the claimed branch:
  - Repos with a tracker: `tracker claim T-NNN`. It creates the branch **and** the worktree and prints `worktree=<path>`. Work there; don't cut another. Exit 4: a leftover comes first, so claim the one it names.
  - Otherwise: `claim-branch <owner>/<repo> <type>/<slug> <base>` (a leftover: `claim-branch --resume <owner>/<repo> <branch>`). Then `git fetch` and `git worktree add <repo>/.claude/worktrees/<slug> -b <branch> origin/<branch>`. Cut it from the **claimed branch**, not from `origin/<base>`: the claim commit is only on the claimed branch, and a worktree cut from base is refused on push.
  - Exit 3 means someone holds it. Pick other work.
- Before writing code, read where the task stands:
  - Tracker: the card `tracker claim` printed (`tracker show T-NNN` reprints it), especially `Next step`, `Blocker` and `Earlier PRs`.
  - Any repo: `gh pr list --head <branch> --state all` for the branch's own PRs, and `git log --oneline origin/<base>..HEAD` for what is already built. On a leftover, finish what remains; don't rebuild it.
  - If the card says nothing about what done looks like, block the task (`tracker block`) instead of guessing.
- If a tree is dirty with someone else's work, leave it alone and use your own worktree.
- Pull with `git fetch --prune`, then `git pull --ff-only`, and only on a clean tree. Commit WIP before you merge or rebase.

## 3. Build
1. Write a failing test first where one fits. Then make the smallest root-cause fix.
2. Run the checks that prove it, using CI's own commands: the touched tests, lint and types. CI or the pre-push hook runs the full suite; read its result before you merge. To keep the exit code, use `cmd > /tmp/x-$$.log 2>&1; echo "exit=$?"`; a pipe to `tail` hides it.
3. Read your diff as a hostile reviewer. Check every consumer of any new field or state.
4. Run the real thing once through its real entry point (UI, API, Telegram, CLI) and keep the output.

## 4. Open the PR
- Open a **draft PR to the integration branch**: the repo's integration branch (the conf's `BASE`, for example `beta`), otherwise what the repo or its job file names.
- Merge `origin/<base>` in before you push. Push only your own branch.
- The PR body says:
  - first line, for a tracked task: `Closes T-NNN`, or `Part of T-NNN` and then a `Left: <what remains>` line. The tracker and the queue read only this; a PR without it leaves the task open and gets it rebuilt. A side fix on another branch says `Part of`; it does not replace the task's own PR.
  - what changed
  - the commands you ran, with their output
  - `Checked first:` (what already existed)
  - `NOT VERIFIED — <reason>` for anything you couldn't run
  - `## Preflight`: one line per item of the `builder-preflight` skill (code changes only)
  - `Verify after deploy: <command or SELECT> → <expected> (readable after <when>)` when the outcome only shows on prod

  Follow any extra fields the repo's template or CI requires.

## 5. Merge, promote, deploy
- Asking for the work authorises merging it to the integration branch on green CI. Don't stop to ask.
  - Claude merges.
  - Codex and Cursor stop at the draft PR.
- **Waiting on CI is not a verdict.** After the push, run `gh pr checks <n> --watch --interval 30` as a background command. It wakes the session when CI finishes. Then merge on green with `--match-head-commit <sha you checked>`, or fix on red.
- **Hand the wait to pr-watch** when CI or a deploy would outlast the session: `pr-watch add <n> -R <owner/repo> --then merge|promote [--task T-NNN --project <p>]`, then end with `Verdict: YES (handed to pr-watch #<n>)` (`owner/repo#<n>` outside that repo). The VPS timer merges on green through pr-automerge, reruns a red once, and on a second red notes the card and pings. The Stop hook accepts that line only while `pr-watch has <n> -R <repo>` finds the entry. Works from the laptop too (it forwards over ssh).
- Tracked task waiting on CI or review: `tracker beat T-NNN --status "In review" --pr <n>`, so the lease (6 h) does not hand it to someone else.
- **Promotion to `main`** carries work that already passed its gate. It needs no new review or verification. Build it as a merge, never directly from `beta`, because beta can't take main's merge commits:
  ```bash
  git checkout -B chore/promote-<slug> origin/main && git merge origin/beta
  ```
  Open the PR, then `gh pr merge <n> --merge`. Never `--squash`: it strands the main→beta sync.
- "You do it" from the founder covers the whole chain: ready, merge, promote, deploy, post-deploy check. Stop only on red CI or a real surprise.
- After the deploy:
  - Confirm prod actually moved. Use the deploy check in the project's facts file (for example the service's start time on the server, later than the promotion PR's `mergedAt`).
  - Drive the change once through the real path yourself. Never hand the live test back.

## 6. After the merge
- Tracked task: `tracker done T-NNN --pr <n>` (or let `tracker sync` read the `Closes` line).
- A `Part of` PR that waits on prod: `tracker wait T-NNN --pr <n> --check "<its Verify after deploy line>" --from <YYYY-MM-DD>` (status Waiting, the slot frees). The daily `verify-after-deploy` routine runs the check from that date and closes or reopens the task with the numbers. Never `tracker park` a merged task: park is only the founder's "later", and it refuses a merged row.
- Abandoning a task: `tracker release T-NNN`, or `claim-branch --release <owner>/<repo> <branch>` for a claim with no work. An empty claim left behind blocks the task for 12 hours.
- Remove your worktree: `git worktree remove <path>`.
- Save real decisions and root-caused bugs to the brain with the project tag, if you run a shared-memory MCP (skip otherwise).
- Drop any file-memory pointer for the merged PR.
