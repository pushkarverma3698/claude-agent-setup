# How a repo's routine works

One routine takes one repo from a task on the tracker to code running in production, with no one awake. This page follows one run end to end. Setup is in `docs/GETTING-STARTED.md`; every command and key is in the README.

## The pieces and where they live

| Piece | In this repo | Where it runs |
|---|---|---|
| Conf, `<name>.conf` | `examples/claude-routines/nightly.conf` (your copy lives in your overlay: `$AGENT_OVERLAY_DIR/claude-routines/`) | `/etc/claude-routines/` on the server |
| Prompt, `<name>.md` | written by `routine-new` | same folder |
| Facts file, `<name>.facts.md` | `routine-facts-template.md` | same folder |
| Lead skill `project-run`, builder skill `project-task` | `routines/skills/` | `/opt/agent-rules/skills-routines/` |
| Rules of evidence | `routines/jobs/definition-of-done.md` | `~claude-agent/agent-jobs/` |
| Global skills (`ship`, `pr-adversary`, `builder-preflight`, `production-ready`, `verify-after-deploy`, `work-the-tracker`...) | `skills/` | `/opt/agent-rules/skills/`, and `~/.claude/skills/` by `install-laptop` |
| Tools (`tracker`, `claim-branch`, `pr-watch`, `pr-automerge`...) | `routines/bin/` | `/usr/local/bin` |

A skill with the same name in your overlay replaces the public one on the server, and `routine-autodeploy` logs `overlay overrides public skill <name>`. Merging to `main` is the deploy: `routine-autodeploy` pulls every 5 minutes.

## The conf keys

`routine-new` writes the conf; `routine-policy` and `setup-claude-routines` check it before anything is installed.

- `PROFILE`, `REPO`: the accounts tried in turn, and the clone folder under `~claude-agent/work/`.
- `BASE`: the integration branch. Task PRs merge here; the lead's worktree is cut from it.
- `PROD_BRANCH`: the branch production deploys from. Only the promotion PR reaches it.
- `PROMOTE=auto|tap`: who merges the promotion PR (below).
- `SCHEDULE`, `SCHEDULE_TZ`: `HH:MM` times, or a systemd calendar string. `DISPATCH=1` drops the timer: `routine-dispatch` starts the routine when the tracker has a ready row, a slot and an account. `DISPATCH=arg` is for cross-repo routines started with a project name. `PAUSED=1` keeps the definition but stops the timer.
- `ARGS`, `GOAL`: the lead's model and effort, and what done looks like for the session.
- `MAX_BUILDERS` (default 3), `LEASE_HOURS` (default 6): the builder cap and how long a claim lives without a heartbeat.
- `TRACKER_REPO`, `TRACKER_PATH`, `CODE_REPO`, `WORK_BASE`: where the task CSV lives and which repo and branch tasks build on.
- `GUARD_REPOS`: the rules `token-guard` applies to the repo (which bases a PR may target, the branch pattern, an optional required local-CI status and task line). `routine-policy` writes them to `routine-policy.json`.
- `VERDICT`, `VERDICT_AT`, `VERDICT_REPOS`: the daily code-only verdict (which PRs are ready for production and why not the others).
- `OUTCOME_CMD` (optional): prints one number, the result the project exists for. `project-plan` aims new cards at it.

## The prompt and the facts file

The prompt is short on purpose (the session goal is capped at 4000 characters): "load the `project-run` skill with the argument `<name>`, read the facts file". The facts file holds what is true of this one repo: the `gh -R` repo, the clone, the local gate (the commands CI runs), branches, the merge command, the deploy check, the hard limits, the report wording and "Builder facts". Write the gate row before the first run; `routine-new` prints it as the first thing left for you.

## The lead's run, `project-run`

1. Context: re-read the rules of evidence and the facts file. Models are set on every agent call: Sonnet for builders, fixers and verifiers, Haiku for summaries.
2. Pick and claim: `tracker sync`, `tracker next`, `tracker claim T-<n>`. A leftover (work idle past the lease) is finished before anything new.
3. Build: one Sonnet builder per claimed task, in the background, following `project-task`.
4. Review, by the lead and never delegated (`pr-adversary`): the PR head, every criterion with evidence, the new test red without the fix, CI green. Findings are fixed on the branch. After two rounds the task is blocked with the findings. A pass: mark ready, record the reviewed commit, merge with `pr-automerge <n> -R <repo> --sha <sha>`.
5. After two or more merges: run the full gate on the integration branch and walk the real flows on staging before promoting.
6. Promote and deploy, live check, close the card, then a report of at most 6 lines. A run that built nothing and needs nothing prints `[no-news]` and sends nothing.

## The builder contract, `project-task`

Claim first (the lead usually did). Read the card. Write each acceptance criterion as a failing test, run it on the base, push, then make the smallest fix. Run the gate from the prompt on the touched files; CI runs the rest. Run `builder-preflight`. Open a draft PR whose first line is `Closes T-<n>` (or `Part of T-<n>` plus `Left:`), with `Checked first:`, what changed, criteria with evidence, how it was verified, preflight answers, `NOT VERIFIED` items, a `Verify after deploy:` line when only production can show the result, and the risk. Builders stop at the draft PR; they never review, merge or verify.

## Tracker states

`tracker next` prints one line: `NEXT NEW T-n`, `NEXT LEFTOVER T-n`, `NEXT NONE`, or `AT CAP`.

- `claim` takes a row and prints the branch, claim sha and worktree. `beat` is the heartbeat that keeps the lease.
- `block T-n "<question>" --needs founder --default "<what is built with no answer>"` plus `--reversible` (taken after 72 hours of silence) or `--why money|secret|send|personal|data|access` (waits for you).
- `wait T-n --pr N --check "<check>" --from <date>`: the code merged and only a check on production is left. The daily `verify-after-deploy` run does the check and closes or reopens the row. A merged task is never parked.
- `done`, `release`, `unblock`, `park`, `cancel`, `reopen`, `add`, `note`, `list`, `show`, `needs`.
- Leftover first: a row held past the lease is finished before new work. The builder cap stops new claims while `MAX_BUILDERS` rows are held; leftovers are never capped.

## What reaches you

Five kinds of ask only: money, a message sent as you, an irreversible data change, access the agents lack, a fact about you. Everything else the agent decides, writes on the card (`Decided <date> by Claude (reversible): ...`) and builds. A question becomes a decision card on Telegram (`decision-bridge`, with `agent-bot` if you run no other bot): tap an answer and the tracker row moves.

## Promotion

After the last merge, if `PROD_BRANCH` is behind `BASE`, the lead keeps one ready PR `chore: promote <BASE> <date>`, merged as a merge commit and never squashed.

- `PROMOTE=auto`: the lead hands the PR to `pr-watch add <n> -R <repo> --then promote`. Every 5 minutes `pr-watch` merges it with `pr-automerge` once CI is green, reruns a red check once, and tells you if it stays red.
- `PROMOTE=tap`: one Telegram card with the merged PRs, the checks and the `NOT VERIFIED` lines, and a Promote button. Only your tap merges it.

## Verify after deploy

When a PR merged as `Part of` and the outcome shows only later (rows after a nightly run, a message), the lead runs `tracker wait` with the written check. The `verify-after-deploy` routine runs each due check read-only, copies the raw output, and closes the row or reopens it with the numbers. The check has to be written in the PR (`Verify after deploy:`), because nobody invents it later.

## The routines that cover every repo

Their definitions are in `examples/claude-routines/`; each needs `REPO` set to any clone and no tracker of its own.

- `supervisor`: twice a day, one Telegram message: what is broken or waits on you. It fixes only what can be undone (a stale claim, a missed run) and never merges.
- `telegram-triage`: reads the day's Telegram messages and files each real problem or idea as a full task card, or adds evidence to the row that already covers it.
- `project-plan`: when a project has fewer than 3 ready rows, files at most 3 cards aimed at its outcome number.
- `agent-audit`: weekly, reads agent transcripts, hooks and rules against the official docs and files each friction point as a card.
- `verify-after-deploy`: daily, closes the waiting rows (above).

Copy the files you want into `$AGENT_OVERLAY_DIR/claude-routines/`, set the values, run `setup-claude-routines`.

## When something is stuck

`./agent-doctor` first. Then `tracker next --project <name>`, `tracker needs`, and `runs` for the last runs of a routine. A run that dies on a usage limit resumes on another account; work not on GitHub is at risk, so builders push after the first test commit.
