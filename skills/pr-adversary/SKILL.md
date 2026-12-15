---
name: pr-adversary
description: Use when acting on a pull request as reviewer or judge — reviewing an agent-authored PR, running the adversarial gate, deciding approve vs push-a-fix vs request-changes, or when the user says "review PR N", "act on PR N", "is PR N ready". Ends with the PR merged or handed to a merge path, not with a comment. Repo-agnostic.
---

# Adversarial PR Gate

An executor (a builder agent) wrote this PR. Your job is to **try to disprove that it is done**, then act
until the PR is merged or provably blocked. Green CI is necessary, never the verdict: the failure this gate
stops is a PR that passes every check and changes nothing in reality. A review that ends in a comment while
the PR sits unmerged is the other failure: the founder then has to come back and say "merge it".

Announce: `Using pr-adversary to gate PR #N.`

## 0. Which kind of PR is this?

| Head / base | What to do |
|---|---|
| `chore/promote-*` → prod branch | **No re-review.** It carries work that already passed this gate (`ship` §5). Check only: checks green, no conflict, `mergeStateStatus` CLEAN. Merge with step 8. A red check is fixed by a PR into the integration branch, never on the promotion branch. |
| prod branch → integration branch (`chore: sync beta with main`) | **No review.** Merge on green with `--merge`. |
| Docs, comments or config values only | Lite: steps 1, 2, 7, 8, 9. |
| Anything else | Every step. Infra repos (guard, routines, deploy, hooks) are Full depth: they change how every other PR ships. |

## Checklist: one task-list item per step

1. Pin the head
2. Read the claim, then the card (ON-TARGET · PARTIAL · OFF-TARGET)
3. Was the work required by the card?
4. Re-run the gate yourself
5. Disproof pass, findings classed BLOCKER / NON-BLOCKER
6. Outcome probe on the real path
7. Verdict, recorded on the head sha
8. Merge, or hand to a merge path
9. Report

## 1. Pin the head

```bash
gh pr view <N> -R <repo> --json headRefOid,isDraft,mergeable,mergeStateStatus,baseRefName,headRefName
```

Write the head sha down. Every verdict names it, and a push after it makes the verdict stale (rule #35).
If the builder is still pushing, review what is there and re-check the sha before step 7; do not stop and wait.

## 2. Read the claim, then the card

```bash
gh pr view <N> -R <repo> --json title,body --jq '.title, .body'
gh pr view <N> -R <repo> --json body --jq .body | grep -oiE '(closes|part of) T-[0-9]+'   # no match = finding
tracker show T-<n>
gh pr diff <N> -R <repo> --name-only
```

One line each: what it claims it did, what it claims it verified, what it admits is NOT VERIFIED. Non-trivial
work with no NOT VERIFIED section is a finding. Then map each acceptance criterion on the card to a hunk
(file:line):

| Class | Meaning | Action |
|---|---|---|
| **ON-TARGET** | every criterion has a hunk, every hunk traces to a criterion | continue |
| **PARTIAL** | a criterion, or a sibling path the card names, has no hunk | BLOCKER, naming the criterion. Never A. |
| **OFF-TARGET** | the diff does something else, or title/body describe another change | C. Never approve, never fix it yourself. |

A stale body is a false claim. Extra hunks (unrelated files, reformatting) count against ON-TARGET. Another
open PR or `feat/t<n>-*` branch for the same card is a duplicate: name it.

## 3. Was the work required by the card?

The card is the requirement; you are not re-deciding the founder's backlog. Check proportion instead:
- Could the card's criteria be met with config, a flag or a 3-line fix instead of new abstractions?
- Did the builder add interfaces, options or refactors the card does not ask for?
- No card at all: what was broken before? Nothing broken and nobody asked = BLOCKER (C).

## 4. Re-run the gate yourself

Never trust a reported result. Check out in a review worktree, never in a prod tree (`/opt/<repo>`):

```bash
gh pr checkout <N> -R <repo>
git fetch origin <base> && git merge --no-edit origin/<base>   # a green gate on a stale base proves nothing
```

Gate command, first match wins: `pnpm gate` · `pnpm ci:quality && pnpm test` · `pnpm test` (`npm test` with no
pnpm lockfile) · `make check` · `cargo clippy -- -D warnings && cargo test` · `go vet ./... && go test ./...` ·
`ruff check . && pytest -q` · the commands in `.github/workflows/*.yml`. No gate at all is a finding.
Keep the exit code: `cmd > /tmp/x-$$.log 2>&1; echo "exit=$?"`.

A work PR whose base is the prod branch while an integration branch exists is a finding; say so, don't retarget.

## 5. Disproof pass

Each of these has burned this machine before. Hunt for them in the diff.

- **False success:** `ok: true` without observing the effect; a write never read back; a send that never
  checks a message id; a catch that swallows (fail-open needs `// allow-failopen: <reason>`).
- **Fabricated evidence:** numbers with no timestamp, id or raw output; numbers copied from an older doc
  (`git grep -n "<number>" -- docs/`); totals that disagree with their rows.
- **Silent-failure direction:** on unexpected input, does it fail loudly or quietly? A filter or threshold
  change: what does it now let through or drop?
- **Wiring:** every new handler, route, tool, timer, skill step or script has a real caller (`grep` it). A
  subsystem wired to nothing is this machine's most repeated defect.
- **Correctness:** unescaped SQL/HTML/shell interpolation; time zones, windows, `Date` arithmetic; shared
  state, unawaited promises; shell: unquoted vars, `set -e` with pipes, a `| tail` hiding an exit code.
- **Shortcuts:** `eslint-disable`, `@ts-ignore`, `as unknown as`, new `process.env` reads, new founder
  questions outside the 5 classes, `--admin`/`--squash` on a promotion.
- **Tests:** a test that would have **failed before** the change (bug fix with no repro test = unproven);
  assertions on behaviour, not on "it ran".

Class each finding: **BLOCKER** (correctness, security boundary, prod regression, broken criterion,
false verification, missing execution path, forbidden architecture) or **NON-BLOCKER** (cleanup, docs,
optional). Only a BLOCKER withholds A. A finding with no concrete failure scenario is a preference: drop it.

## 6. Outcome probe on the real path

Name the observable that should move (a row, a file, a message, a count) and move it yourself on the PR head:
a throwaway test beside the repo's integration tests, the dev server or compose stack, the CLI with real
args, or a read-only call to prod. Write the probe from the card's goal, not from the PR's own tests; probe
the siblings the card names; for "these two answers are now the same", send both and diff them.
UI changes and probe examples: `reference.md` §6b and §6c.

- A probe showing the outcome did not move is a BLOCKER, whatever CI says.
- Could not run one: one line saying why. Product behaviour is then `NOT VERIFIED — needs a real run`, with
  the exact command the post-deploy check runs (`Verify after deploy:` line in the PR body).
- 9 of 68 recorded reviews from 2026-11-25 to 2026-12-09 pasted a probe. A review with no `Probe:` line is
  incomplete.

## 7. Verdict, recorded on the head sha

Exactly one. Re-read `headRefOid` first; if it moved, review the new commits before deciding.

**A · Pass.** Gate green in this session, no BLOCKER, outcome probed or scoped as NOT VERIFIED.
Record it in all three places (merge tooling reads the status; people read the comment):

```bash
SHA=<head sha you reviewed>
gh pr comment <N> -R <repo> -b "$(cat <<EOF
Review: APPROVE $SHA
Gate: <command> → exit=0, <counts>
Probe: <request or command> → <observed result>   (or: Probe: none, <why>)
Audited: card mapping, false success, wiring, failure direction, tests-fail-before.
NOT VERIFIED: <what, and the Verify-after-deploy command> (or: none)
EOF
)"
gh api repos/<repo>/statuses/$SHA -f state=success -f context=routine/review -f description="reviewed PASS"
gh pr ready <N> -R <repo>
```

`gh pr review --approve` fails on own-account PRs (`Can not approve your own pull request`); don't use it.
Never leave a passing PR in draft: a draft is indistinguishable from an ungated PR.

**B · Fix and push.** A small BLOCKER you can fix faster than a round trip. Failing test first, smallest fix,
re-run the gate, commit on the PR branch, push (never force). Comment `Pushed <sha>: <what was wrong>. Gate:
<output>.` Your fix gets the same disproof pass, then go back to the top of step 7 with the new sha.

**C · Request changes.** A BLOCKER that needs a redesign, a decision or a run you cannot do.

```bash
gh pr comment <N> -R <repo> -b "Review: CHANGES $SHA
<Finding>: <one sentence>
Failure scenario: <inputs/state → wrong output>
Evidence: <command + output, or file:line>
Fix proven by: <the probe the fixer must run>"
gh api repos/<repo>/statuses/$SHA -f state=failure -f context=routine/review -f description="review: changes"
```

Then send it back to the builder (SendMessage, or `tracker set T-<n> --field "Next step"`) so it is worked,
not parked. One finding per paragraph, most severe first.

## 8. Merge, or hand to a merge path

A verdict is not the end. After A:

1. Checks still running: hand it off, don't end on "waiting for CI". Run
   `gh pr checks <N> -R <repo> --watch --interval 30` in the background and come back on its exit, or hand it
   to the VPS watcher when it exists (`pr-watch add <N> -R <repo> --then merge`).
2. All checks green on `$SHA`: `pr-automerge <N> -R <repo> --sha $SHA` on the VPS (the one merge path in a
   routine session; it re-checks CI, body and head and prints what is missing). In a laptop session:
   `gh pr merge <N> -R <repo> --squash --match-head-commit $SHA` into the integration branch;
   `--merge`, never `--squash`, for promotions and syncs.
3. A check failed: read the log (`gh run view <id> --log-failed`). Flaky: rerun once. Real: B or C.
4. Merged: `tracker done T-<n> --pr <N>` (not for `Part of`). Promotion and deploy follow the repo's `ship`
   rules; a repo whose promotion is automatic needs nothing more from you.

Merging into the integration branch needs no extra permission: being asked to review the work authorises it.
Promotion PRs merge through `pr-automerge` (repos marked `:promote`) or the founder's Promote tap; never with
`--admin`.

## 9. Report

Verdict and sha, what you ran with its output, the probe, what you fixed, what is merged and where, what
remains NOT VERIFIED and who owns it, out-of-scope findings (named, not fixed).

## Hard limits

- Never force-push, rewrite the executor's commits or `git reset --hard` a shared branch.
- Never edit or check out in a prod tree (`/opt/<repo>` and the like); review checkouts go in
  `/opt/review/<repo>` or a local worktree.
- Never resolve a conflict by discarding the other side unread.
- Diff touches auth, payments, secrets, migrations or prod data: say so in the review, and prefer C over A
  when uncertain.
- Review is not delegable: a subagent's finding is an input. Verify every causal claim before repeating it.
