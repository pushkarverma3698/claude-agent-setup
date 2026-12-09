---
name: onboard-repo
description: Use when the founder wants a new repo built by the scheduled routine ("onboard <repo>", "set up the routine for <repo>", "add <repo> to the nightly builds", "make <repo> work like FounderOS"). Runs routine-new as a dry run, fixes what would stop it, runs it for real, and checks the routine, its two skills, the guard policy and auto-merge are live.
---
# Onboard a repo onto the scheduled routine

One command does the setup: `routine-new` in claude-agent-setup. It writes the routine conf, the `<name>-run` skill (the lead's steps: tracker, builders, review, promotion, report) and the `<name>-task` skill (the task contract builders and phone sessions follow), adds the repo to the guard policy and to `AUTOMERGE`, arms the timers and self-checks. This skill is the order to run it in.

## Ask first (only these)
1. The repo `owner/repo` and its integration branch (where task PRs land; `beta` when the repo has one, else the default branch).
2. Run times, `HH:MM` and the zone (default: two runs, `03:04 15:00` in the founder's zone).
Everything else has a default; do not ask about it. Never guess a repo name.

## Steps
1. `cd <your claude-agent-setup clone> && git pull -q --ff-only`. Read `routine-new`'s header (lines 1-60) once.
2. Find the boot check: `gh run list -R <repo> -L 5 --json name,conclusion` and the job names in `.github/workflows/*.yml`. A job that builds and starts the app is the `--boot-check <name>`; none → leave it out (the run's Step 0 adds one).
3. Dry run, and fix every `WOULD STOP` it prints before going on:
   `./routine-new <repo> <base> "<times>" --tz <zone> [--boot-check <name>] --prod-branch <branch> --promote auto|tap --dry-run > /tmp/x-$$.log 2>&1; echo "exit=$?"`
   A private repo on a free plan cannot get branch protection: say so, then add `--allow-unprotected` (the guard hook still refuses merges outside the integration branch).
4. Real run: the same command without `--dry-run`, plus `--paused` when the repo has no CLAUDE.md / AGENTS.md naming its test commands. Read every numbered line; any `routine-new:` error is the next problem to fix, then re-run (each step skips what exists).
5. Check it is live, and show the output:
   - `ls $AGENT_OVERLAY_DIR/routines/skills/<name>-{run,task}/SKILL.md`
   - `ssh "$AGENT_RULES_HOST" 'ls /opt/agent-rules/skills-routines/<name>-run /opt/agent-rules/skills-routines/<name>-task; grep AUTOMERGE /etc/claude-routines/routines.env; systemctl list-timers --all | grep <name>'`
   - `tracker next --project <name>` prints a `NEXT` line.
6. Fill the `local gate` row of `<name>-task/SKILL.md` with the exact commands CI runs (from step 2), run `sync-agent-rules`, then commit the overlay change through its own PR.
7. Queue work: the founder's ideas go in with `tracker add --project <name> "<title>" --type feature|bug|improvement|chore --notes "<what done looks like>"`; delete the seeded example row T-1.

## Report
What is live (routine name, run times, auto-merge entry), the command output that shows it, and what is left for the founder: the `== left for you` lines routine-new printed, one per line, each with its link or command. `--paused` used → the last item is arming it.

## Remove
`./routine-new --remove <name>`: deletes the conf, both skills and the `AUTOMERGE` entry (when no other routine builds that repo), then disarms the timers. The clone, the tracker and branch protection stay.
