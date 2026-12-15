# Evidence rules and Definition of Done (every scheduled job)

Every agent follows this file; job files point here. Where a job file differs, this file wins.
## Hard rules (the only absolute ones)
1. Production is off limits: no push/merge to the production branch (`PROD_BRANCH`) of the code repos except through the promotion step of `project-run`, no SSH to prod beyond what a project's facts file allows read-only, no force-push.
2. Secrets stay out of commits, PR text, logs, reports and the brain. `ENCRYPTION_KEY` handling never breaks existing ciphertexts.
3. Migrations are additive (expand now, contract later).
4. Evidence is real: every claim comes from something run or read this run. If it didn't run, say so.
5. Tests are never edited, skipped or suppressed to go green (`--no-verify`, `eslint-disable`, `as unknown as`, catch-and-ignore). Fix the cause. Exception: the task itself changes that behaviour; cite it.
6. Merge only the reviewed commit, only into the project's integration branch (`BASE` in its conf), with
   `pr-automerge <n> -R <repo> --sha <reviewed sha>` (the only merge path in a routine session; it checks CI and the body, merges, or prints what is missing) after checking `gh pr view <n> -R <repo> --json baseRefName,headRefOid` shows that base and that SHA.

## Shell rules
1. Your own worktree. The lead's cwd is `/home/claude-agent/work/wt/<routine>`. A builder makes its own from the repo's clone:
   `git -C /home/claude-agent/work/<repo> worktree add -b <branch> /home/claude-agent/work/wt/<routine>-<slug> origin/<base>` (resume: `worktree add` the existing branch),
   then works only there; never in the shared clone or another agent's worktree. Install there: `npm ci --no-audit --no-fund --engine-strict=false`
   (if the host's node differs from the repo's, the project's facts file says what works). Never link or share `node_modules`. You decide dependencies; the PR body gives why, licence, last release date.
2. Heavy commands (install, lint, typecheck, test, build) run two at a time across all agents: token-guard and the pre-push hook make them wait for a slot, so run long ones in the background (unlimited checks froze the server; one at a time held five builders for hours). One full test run per PR: the pre-push hook's. PR bodies and comments: Write to `/tmp/<job>-<n>.md`, then `--body-file`.

## 1. Facts and sources
- Cite the source of each fact and criterion: command output, `file:line`, issue/spec quote, CI log, or a founder answer. Unknown behaviour: run it or read its source. A criterion with no source, or two readings that change what users see, becomes a founder question (section 4): pick the better reading, build it if we can undo it and say so in the PR; ask only when you cannot judge, with that reading as the `--default`. Build the rest.
- A third-party call new to the repo: fetch its docs via context7 (`resolve-library-id`, then the docs tool) for the `package.json` version and quote the line in the PR; not in context7: the official docs page or the SDK source. SDK wins on disagreement; say so.

## 2. What counts as evidence
| Claim | Evidence |
|---|---|
| Bug fixed / behaviour added | A test that fails on the base and passes with the change, both outputs and commands. |
| Tests pass | pass/fail/skip counts. Skipped = not run; a test skipping locally must show as run and passed in the CI log. |
| CI green | One final `gh pr checks` output, all pass. While GitHub Actions cannot start (billing limit): the project's own local CI command named in its facts file, whose PASS line posts `local-ci`=success on the head. |
| UI works | A short Playwright script (steps, read-back, screenshot file), not the Playwright MCP. |
| Deployed | Deploy run conclusion plus a probe against the deployed URL. |
| Not verified | Named under "Not verified", with why and who can verify. |

## 3. Definition of Done (all true, or it is not done)
1. Every acceptance criterion met, each with evidence.
2. A regression test failed before and passes after; full CI green, no unexplained skips.
3. Reviewed by someone who didn't write it: the lead reviews agent work; a lead fix beyond one line or mechanical gets a fresh-context Sonnet verifier on the final diff. Reviews flag correctness and requirement gaps only.
4. Works end to end on the real path. A project with a staging deploy: the staging deploy after the merge to the integration branch is green (red = revert), and the task's own acceptance criteria are exercised on staging (API with `curl`, UI with Playwright against the staging URL the facts file names), responses and screenshots in the PR. Staging unreachable or not deployed is a blocker to route around (read its logs, run the deploy workflow's steps by hand), not a "Not verified" line; only a founder-only step (a cloud console, billing, a store submission) goes to founder-actions.md. GitHub Actions not starting (jobs with no steps, billing): run the repo's full suite and lint on the merge commit yourself (pass/fail/skip counts) before calling it green. A project with a database: integration tests on real local services over HTTP.
5. Nothing half done: no stubs, TODOs or follow-ups. Work behind a default-off flag is done once merged, with the flag-on steps in founder-actions.md.
6. PR body holds the evidence, "Not verified", and Risk.
7. Tracker is truthful: the PR body's first line is `Closes T-<n>` (or `Part of T-<n>` plus `Left:`); the row is `Done` only when 1-6 hold. GitHub issues and `agent:*` labels are not the queue.
If 1-6 can't be met: don't merge. Leave a draft PR saying what is missing and what unblocks it, and `tracker block T-<n> "<what is missing>" --needs founder --default "<what happens with no answer>"` plus one flag:
`--reversible` (we can undo it: 48 h later `tracker next` takes the default and the task is built) or `--why money|secret|send|personal|data|access` (only he can answer; it waits).

## 4. Blockers
- Try every route first. Only founder-only steps stay blocked (console, secret, payment/account setting, a product choice with two valid answers). Append one line to `/home/claude-agent/agent-jobs/founder-actions.md`:
  `- [ ] YYYY-MM-DD | <project> | <link> | <ask> | <numbered steps or the question with options> | <what the agent does after>`
- Each run start: verify the unchecked items of your project (don't trust), tick done ones, resume that work.
- The report's last line starts with "Needs you: <n>" (the verdict script looks for it) and names every open item in plain words after "You need to:" (or "nothing needed from you").
- A blocking failure you cannot route around: one `claude-notify "❌ <plain job name> is blocked: <why, plain words, no ids>\nYou need to: <what only the founder can do, or: nothing, it retries on its next run>" || true`, then finish the report.

## 5. Start, end, resume
- Start: confirm the base is green (`gh run list -R <owner/repo> --branch <BASE> -L 1`, or the `local-ci` status on its head when Actions cannot start: `gh api repos/<owner/repo>/commits/<BASE>/status -q '.statuses[]|select(.context=="local-ci")|.state'`; none = run the project's local CI command). Red base = task 1.
- A run can die any time (usage limit). The platform resumes it; anything not on GitHub is at risk, so builders push after the first test commit and after every later commit (where the repo's pre-push hook runs typecheck and tests, the first push is the first green commit).
- Leftovers: work of yours untouched for 12 h or more (tracker rows `tracker next` calls LEFTOVER and their open `feat/t*` PRs) is finished before new work, on its existing branch, and counts toward the daily cap.
- End: each open PR is draft-with-reason or ready-with-evidence. Report done / blocked / not started, each with a link.

## Waiting on CI without flooding context
Foreground Bash stops after 10 min. Run each watch with `run_in_background: true`, output to a file, read the result once:
`gh pr checks <n> -R <repo> --watch --fail-fast > /tmp/checks-<n>.log 2>&1` (a minute after the push), or `gh run watch <id> -R <repo> --exit-status > /tmp/run-<id>.log 2>&1`. On failure: `gh run view <id> -R <repo> --log-failed > /tmp/ci-<n>.log`, then a Haiku agent reads its last 150 lines and replies in 8 lines: failed step, first error, `file:line`, flaky or real.
