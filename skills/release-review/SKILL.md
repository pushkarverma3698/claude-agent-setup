---
name: release-review
description: Steps of the daily release review (pr-review routine, 10:30 IST), or when asked to "review beta before it goes to main", "release review <repo>" or "ship this urgent fix to production". Opus reads everything that sits on beta and not yet on main, one verdict per PR, reverts the bad ones on beta, records the verdict on the exact promotion head and saves at most one lesson per project.
---
# Release review: Opus judges finished work once, before it reaches production

Staging (beta) never waits on this. Only the promotion PR into main does: `pr-automerge` merges it only when `release-verdict` approved its exact head (repos in `RELEASE_REVIEW`, `routines.env`). Risky PRs still get their own Opus review before they merge to beta (`pr-adversary`); this skill does not replace that.

## 1. Find the work (before any model: PRECHECK)
The overlay `pr-review.conf` sets `PRECHECK` to `release-review-plan precheck -R <repo> --dir <clone>` for each repo in `RELEASE_REVIEW` (exit 0 if any repo has work). `claude-routine` runs it before the account probe: exit 1 = nothing on beta that main lacks, or the open promotion head already passed and holds all of beta. That day is ledgered `idle` and costs 0 tokens. The session below starts only when there is work.
If there is no open promotion PR yet, `routine-promote <project>` opens it.

## 2. Review in batches of at most 8 PRs
`release-review-plan batches -R <repo> --dir <clone> [--reviewed <file>]` prints one line per batch of at most 8 PR numbers. For each PR give the model its card (`tracker show T-n`), the PR body and diff, and its first review comment. One verdict per PR: `ok` or `bad: <fault, file and line>`. Append each judged number to the `--reviewed` file.

## 3. Act on the verdicts
- Every PR `ok`: write the notes file (what was read and run, one line per PR) and `release-verdict <n> -R <repo> --sha <promotion head sha> pass --notes <file>`.
- Each `bad` PR: `release-review-plan revert <n> -R <repo> --dir <worktree> --project <p>` reverts it alone on beta through a PR and reopens its card. The good PRs stay. Merge that PR (green CI), let `routine-promote` refresh the promotion head, then run `batches --reviewed <file>` again: every PR that reached beta since the first read is a new batch and is reviewed, not skipped. The revert itself is read and the new head gets `pass`.
- Exit 3 from `revert` (conflict, nothing pushed): `release-verdict ... fail --notes <file>`, `tracker reopen`, one `claude-notify`; production waits.

## 4. When it cannot run
No usable account, an unreadable PR, a batch that errors: record nothing. No verdict means `pr-automerge` skips the promotion with `no release review on <sha>`; beta keeps merging. Do not record `pass` to unblock. The next run, or an on-demand run, retries.

## 5. On demand (urgent fix)
`release review <repo>` runs sections 1-4 now for that repo, whatever the hour. A founder tap on the promotion card still merges without a verdict.

## 6. One lesson a day
If a fault shows a repeatable cause, run `release-review-plan lesson <project> <owner/repo#n>` with the PR that proves it. It exits 0 once per project per UTC day and refuses without a PR. Only on exit 0: `save_bug` (or `save_decision`) with the project tag, one fact. Otherwise put it under `Left:` in the notes file.

## Report
One line per repo: `<repo>: <n> PRs, <ok>/<bad>, verdict on <sha7>` or `nothing to review`. No other output.
