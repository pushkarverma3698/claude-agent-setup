# claude-agent-setup

Hooks, routines and helper scripts for running Claude Code (and other coding agents) on a laptop plus one VPS.

## What is here

- `token-guard.py`: PreToolUse/SessionStart hook. On the VPS it runs in full mode; on a laptop it runs with `--pr-only`, where it checks PR bases, PR bodies and merge targets. Before every non-delete `git push`, in any repo, it runs `tracker check` in the push dir and refuses the push when the session was taken over (exit 5) or the check fails or times out (fail closed); it skips this when `tracker` is not installed. When the repo has a commitlint config and `node_modules/.bin/commitlint`, it also lints the commits no remote has yet and refuses the push on a bad message, with `git commit --amend` / `git reset --soft` advice that needs no force-push (T-66); without either, CI stays the gate. It reads per-repo rules from `routine-policy.defaults.json`, overlaid by `routine-policy.json`. The rules live in `token_guard/` (one module per concern); `token-guard.py` only routes each event to them, so install copies both: `token-guard.py` and the `token_guard/` directory go side by side, and the hook refuses every call (exit 2) if the directory is missing. Tests: `claude-remote-hooks/test-token-guard.sh`, and `claude-remote-hooks/test-token-guard-golden.sh`, which replays every call that suite makes plus a few direct ones and requires the exit code, stdout and stderr to match `testdata/token-guard.golden` byte for byte.
- `wip-save.py` (in `claude-remote-hooks/`): Stop, StopFailure and SessionEnd hook, plus a 10-minute sweep (`claude-wip-sweep.timer` on the VPS, `com.turicks.wip-sweep` launchd agent on the laptop, installed by the overlay's `sync-agent-rules`). It pushes each worktree's unpushed commits and uncommitted files to `refs/wip/<branch>` on GitHub, so work never lives only on one disk. See "Unpushed work and duplicates" below.
- `claude-stuck` (in `routines/bin/`): Notification hook for the server. A session waiting on a permission prompt, an MCP dialog, an agent question or a usage-limit stop sends one `claude-notify` line (folder, what it waits on, the session link when Claude Code supplies one), at most once an hour per session and type. `idle_prompt` is never sent. Wire it with a `Notification` hook whose matcher is `permission_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input|quota_auto_resume_disabled|quota_auto_resume_stale`.
- `verdict-stop.py` (in `claude-remote-hooks/`): Stop hook with two checks on the closing message, each blocking once. A turn that changed files or shipped code needs a `Verdict:` line. A turn that closes on a question (in the message, or in the desktop app's next-step box) needs a line that starts with `money:`, `send:`, `irreversible:`, `access:` or `personal fact:`; otherwise Claude is told to decide it and carry on. Test: `claude-remote-hooks/test-verdict-stop.sh`.
- `guard-bash.sh` (in `claude-remote-hooks/`): laptop PreToolUse(Bash) hook that blocks a recursive force-delete and a direct `git push` to `main`/`master`. Needs `jq`.
- `git-pre-commit` (in `claude-remote-hooks/`): global git pre-commit, installed as `pre-commit` in the `core.hooksPath` directory. Runs `gitleaks git --pre-commit --staged --redact` with the repo's `.gitleaks.toml` (else gitleaks' defaults) and refuses a commit that adds a secret; then runs the repo's own `.git/hooks/pre-commit`. Without gitleaks on `PATH` (or `GITLEAKS_BIN`) it warns and lets the commit through, since CI (`gitleaks.yml`) is the gate. `install-laptop` installs it into the global `core.hooksPath` dir, or into `~/.claude/git-hooks` (set as `core.hooksPath`) when none is set, and leaves a `pre-commit` that is not ours alone. Tests: `claude-remote-hooks/test-git-pre-commit.sh`, `claude-remote-hooks/test-install-laptop.sh`.
- `routine-policy`: builds those rules from the `GUARD_REPOS` lines in your routine confs. `--install` writes them to the laptop and the VPS.
- `setup-claude-routines`, `routine-new`, `routines/`: VPS routines driven by systemd timers.
- `session-brief`: SessionStart hook that prints repo state, open PRs and, optionally, recent brain memories.
- `claim-branch`, `worktree-holds` (in `routines/bin/`): claim a task branch on GitHub before working on it, and tell whether a worktree still holds unpushed work.
- `tracker` (in `routines/bin/`): one CSV task tracker per project, kept in its own GitHub repo, as the single source of truth for who works on which task. See "Tracker" below.
- `claude-login` (in `routines/bin/`, with `claude-login.socket` and `claude-login@.service`): signs a server account's normal Claude login in without a terminal, for the jobs bot's `/login`. The bot talks JSON lines to `/run/claude-login.sock` (group `users`, 0660); the service runs as `claude-agent`, does the sign-in in a private temp config dir, merges `claudeAiOauth` into the profile's `.credentials.json` only when the signed-in email is the profile's own, then restarts that profile's `claude-remote@` units (all if the old login had ended, else only idle ones). Never logs the code, URL, token or email. Test: `python3 routines/tests/test_claude_login.py`.
- `gh-login` and `gh-push-probe` (in `routines/bin/`, with `gh-login.socket` and `gh-login@.service`): the server half of the jobs bot's `/github`. The bot talks JSON lines to `/run/gh-login.sock` (group `users`, 0660): `status` reports claude-agent's GitHub login and whether a push would be accepted; `login` runs gh's device flow in a private temp `GH_CONFIG_DIR`, sends the one-time code, and installs the new `hosts.yml` only when the account is the expected one and `gh auth status` then passes (else the old file goes back). `gh-push-probe` asks GitHub for push rights with a dry-run push to a ref that does not exist, so an unverified email or a lost push right shows even while `gh auth status` is green; it prints one word (`ok`, `email_unverified`, `denied`, `no_token`, `error`) and exits 0 only for `ok`. `claude-auth-check` runs it daily. Never logs the code, a token or an email. Test: `python3 routines/tests/test_gh_login.py`.
- `routine-switch` (in `routines/bin/`, with `routine-switch.socket` and `routine-switch@.service`): switch routines off and on at runtime, or focus every slot on one routine or repo, without a conf PR (routine-autodeploy rewrites the confs every 5 min). State is `/var/lib/claude-routines/switch.json`; `claude-routine`, `routine-dispatch` and `routine-sweep` skip a routine it holds off, and a run already going finishes. `focus <routine|repo|prefix> --for 8h` holds every other routine off except `FOCUS_KEEP` (routines.env; default supervisor and verify-after-deploy); `unfocus`, or the time running out, gives back exactly the earlier per-routine state. Every switch appends to `switch-audit.jsonl` and the journal. The jobs bot's `/routines` and `/focus` talk JSON lines to `/run/routine-switch.sock` (group `users`, 0660). Test: `python3 routines/tests/test_routine_switch.py`.
- `branch-sweep`, `claude-notify`: stale-branch cleanup, Telegram notifications.
- `telegram-log` (in `routines/bin/`): every Telegram message as one digest, so a routine can file what the founder only read on his phone. See "Telegram log" below.
- `agent-bot` (in `routines/bin/`): the Telegram bot for a server with no FounderOS jobs bot (T-159). In the owner's private chat: `/login [profile]` signs a Claude account on the server in again (the link, then the pasted code; the code message is deleted at once and never logged), `/status` lists each account's sign-in and `runs where`, and the decision cards from `decision-bridge` arrive as messages with buttons. It speaks the same socket (`claude-login.socket`) and files (`DECISIONS_DIR`) as the FounderOS bot. Turn it on with `AGENT_BOT=1` in the overlay's `routines.env`, then `setup-claude-routines`: that starts `agent-bot.service` and `decision-bridge.timer` (every minute, in place of the cron line). Only one program may poll a bot token, so leave it off where the FounderOS bot runs. Needs `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (your own user id) in `/etc/claude-notify.env` (`NOTIFY_ENV_SRC`). Test: `python3 routines/tests/test_agent_bot.py`.
- `decision-bridge` (in `routines/bin/`): the tracker half of the Telegram decision cards. Cron runs it every minute as claude-agent (`* * * * * ~/.local/bin/decision-bridge >> ~/.local/state/decision-bridge.log 2>&1`); it feeds waiting questions to the jobs bot and applies his taps. `--once-dry` shows what would be asked. Promotion cards (T-110): `decision-worker.timer` (every 3 min) turns a ready `chore/promote-*` PR of a `PROMOTE=tap` repo into one card with [Promote to prod] [Hold]; the bridge shows it, and a tap runs `decision-worker tap`, which merges through `pr-automerge --sha` only after pr-automerge finds that tap in the bot's `taps.jsonl`. A `PROMOTE=auto` repo gets one info line instead.

## Start here

New owner: `docs/GETTING-STARTED.md` goes from nothing to the first routine run, with a check after each step. What is not covered yet is in `docs/LEFTOVERS.md`.

## Laptop install: hooks and skills

Needs `git`, `python3`, `jq` and `gh`. No VPS needed. Run from the clone:

```bash
git clone https://github.com/pushkarverma3698/claude-agent-setup && cd claude-agent-setup
./install-laptop            # --check: show what would change, change nothing
./agent-doctor --laptop     # one PASS/FAIL line per check, each failure with its fix
```

`install-laptop` copies the four hooks and `token_guard/` to `~/.claude/hooks/`, the `work-the-tracker` and `onboard-repo` skills to `~/.claude/skills/` (a skill that is a symlink is left alone), links `tracker`, `claim-branch`, `worktree-holds`, `pr-watch`, `runs` and `task-doc` into `~/.local/bin/`, writes `~/.config/claude-agent-setup/env` from the example when missing, and registers the hooks in `~/.claude/settings.json`. An existing settings file keeps every other key and hook; a `settings.json.bak-<time>` copy is written before the first change, and a file that is not valid JSON stops the install untouched. A second run changes nothing. Test: `bash claude-remote-hooks/test-install-laptop.sh`.

`agent-doctor` (no flag) checks the laptop, then the server over ssh: the `claude-agent` user and its groups, `claude` installed, routine confs, the Telegram keys (counted, never printed), the sign-in socket and each Claude account's sign-in, `agent-bot`, the housekeeping timers, failed units and free disk. It is read-only and exits 1 only on a FAIL. Test: `bash routines/tests/test-agent-doctor.sh`.

Per-repo PR rules come from `~/.claude/hooks/routine-policy.json`. Without it the guard has no repo rules and lets PR calls through. To write it on the laptop only, from your routine confs (format in `examples/claude-routines/`):

```bash
ROUTINE_CONF_DIR=<your confs> ./routine-policy > ~/.claude/hooks/routine-policy.json
cp ~/.claude/hooks/routine-policy.json ~/.claude/hooks/routine-policy.defaults.json
```

`tracker`, `claim-branch` and the `work-the-tracker` skill need `~/.local/bin` on your `PATH` and a tracker conf (see "Tracker").

## VPS setup: routines

1. Copy `examples/agent-setup.env` to `~/.config/claude-agent-setup/env` and fill it in. `AGENT_RULES_HOST` is required.
2. Keep your private routine confs in an overlay directory (`AGENT_OVERLAY_DIR`). `examples/claude-routines/` shows the layout.
3. Run `./routine-policy --install` (writes the guard policy to the laptop and over ssh to `AGENT_RULES_HOST`; it fails without a reachable host), then `./setup-claude-routines`.

## Run ledger

`/var/lib/claude-routines/runs.jsonl` holds one JSON line per routine run: `claude-routine` adds it when the run starts, `routine-sweep` fills in the end state hourly (a new start of the same routine does it first). Fields and result classes are in `runs --help`.

```bash
runs --since 7d                      # runs and tokens per project and result
runs --since 24h --by routine,account
runs where                           # open runs, and each routine's last result
```

## PR watch: handing a wait to the VPS

A PR that waits on checks should not keep a session open, and a session should not end `Verdict: NO` just because CI is pending (T-112). Register the PR, then end with the handoff line:

```bash
pr-watch add <n> -R <owner/repo> --then merge|promote [--task T-n --project <p>]
# closing line: Verdict: YES (handed to pr-watch #<n>)      (or owner/repo#<n>, or #<n> -R owner/repo)
```

Release review (`RELEASE_REVIEW` in routines.env, space-separated `owner/repo`): a listed repo's promotion merges only after `release-verdict <n> -R <repo> --sha <sha> pass|fail --notes <file>` passed its exact head, or on a founder tap. `routine-promote` stops adding commits to an approved head. Unset: no change.

`pr-watch.timer` (every 5 min, VPS) merges on green through `pr-automerge` only, reruns a red once, and on a second red notes the tracker row (when `--task` is given) and pings once. Entries expire after 48 h with one ping. The Stop hook (`verdict-stop.py`) accepts the handoff line only while `pr-watch has <n> -R <repo>` finds the entry; on a timeout or an unreachable VPS it refuses (fails closed). `pr-watch` run off the VPS forwards over ssh to `claude-agent` there. `pr-watch list` shows what is watched.

## Tests

```bash
./claude-remote-hooks/test-token-guard.sh
./claude-remote-hooks/test-token-guard-golden.sh
./claude-remote-hooks/test-verdict-stop.sh
./claude-remote-hooks/test-wip-save.sh
bash claude-remote-hooks/test-install-laptop.sh
bash routines/tests/test-agent-doctor.sh
python3 routines/tests/test_agent_bot.py
python3 routines/ready/test_claim_branch.py
python3 routines/ready/test_tracker.py
python3 routines/ready/test_telegram_log.py
python3 routines/tests/test_runs.py
python3 routines/ready/test_routine_fixes.py   # some cases need GNU tools (run on Linux)
```

## Onboarding a repo: routine-new

The `onboard-repo` skill runs these steps for you: ask Claude to "onboard <owner/repo>".

```bash
./routine-new <owner/repo> <integration-branch> "HH:MM [HH:MM…]" [--tz <zone>] [--boot-check <ci-check>] --prod-branch <branch> --promote auto|tap --dry-run
./routine-new <owner/repo> <integration-branch> "HH:MM [HH:MM…]" [--tz <zone>] [--boot-check <ci-check>] --prod-branch <branch> --promote auto|tap
```

`--dry-run` runs every read-only check, prints each write it would make (GitHub, VPS, conf folder) and the conf it would write, and exits 1 when a real run would stop. A real run then, each step skipping what exists: checks write access here and for `claude-agent` on the VPS, creates the integration branch, creates and seeds the private tracker repo, protects the branch, clones on the VPS, writes the conf (routine, tracker and `GUARD_REPOS` keys), the run prompt `<name>.md` (loads the shared `project-run` skill with the argument `<name>`) and `<name>.facts.md` (starts `## Project facts (<name>)`: repo, branches with `--prod-branch` as the production branch, gate, deploy check), adds the repo to `AUTOMERGE` in `routines.env` (`:promote` when the integration branch is not the default branch, so promotions merge themselves on green CI), then runs `setup-claude-routines` (it copies the three files to `/etc/claude-routines` on the VPS), and checks that the guard policy on the laptop and on the VPS lists the repo. `--no-deploy` skips the timers but still installs the policy. `--paused` writes `PAUSED=1` in the conf, so the timer is installed but disabled until you delete that line and re-run `setup-claude-routines` (use it to write the job contract before the first run).

It stops, instead of carrying on unguarded, when GitHub refuses branch protection (a private repo on a free plan; `--allow-unprotected` goes on and lists it as a step left) or when the policy does not list the repo. `routine-policy` itself refuses a conf with `CODE_REPO` and no `GUARD_REPOS` entry for that repo in any conf.

It ends with the steps left for you, normally two: write the local gate in `<name>.facts.md` (then `setup-claude-routines`) and replace the example row `T-1` in the tracker.

Task ids must be `T-<number>`: the tracker's default `ID_RE`, the `feat/t<N>-` branch regex `routine-new` writes, and the guard's PR-body task line (`task=T-NNN` in `GUARD_REPOS`; `token-guard.py` matches `Closes T-<N>` / `Part of T-<N>` only) all assume it. A repo with another id scheme is not covered by this setup.

## Tracker

`routines/bin/tracker` keeps task state in a CSV inside a GitHub repo. Only this tool writes the file, through `gh api` (the contents API), and every write is a compare-and-swap on the file sha: on a conflict the same change is re-applied to the fresh file and re-validated, so a claim on a row someone took meanwhile fails with exit 3 instead of overwriting.

Config is `<project>.conf`, a bash fragment, found in `$TRACKER_CONF_DIR`, `/etc/claude-routines` or `$AGENT_OVERLAY_DIR/claude-routines` (or `--conf PATH`). Select it with `--project NAME` or `$TRACKER_PROJECT`; with neither, the conf whose `CODE_REPO` matches the current clone's origin is used.

```bash
TRACKER_REPO=acme/tracker      # repo holding the CSV
TRACKER_PATH=backlog.csv
CODE_REPO=acme/app             # repo the work branches live in
WORK_BASE=main                 # branch new work is cut from
BRANCH_FMT='feat/t{num}-{slug}'
ID_RE='T-\d+'
LEASE_HOURS=6
MAX_BUILDERS=3                 # new claims stop while this many rows are held; 0 = no cap
NOTIFY_CMD=claude-notify       # gets the message on stdin
```

The tool adds eight columns (Holder, Environment, Run, Branch, PR, Blocker, Next step, Updated); `tracker migrate` appends them in one commit, and write commands refuse to run until they exist.

The tracker CSV is the only task queue: GitHub issues are not imported (`ISSUE_IMPORT` was removed on 2026-11-27 and a conf that still sets it is refused). The dependency column (`DEPS_COL`) holds ids of this file (`T-12`) and rows of another project's tracker as `<project>:<id>` (`oplify-api:T-344`); a row waits until every one is Done, and a dependency project that cannot be read keeps it waiting. `BLOCK_COL` (default `Blocked by`) is optional: `next` skips a row whose `BLOCK_COL` matches `BLOCK_RE` and says why.

Commands: `sync`, `next`, `add "title" --type feature|bug|improvement|chore [--priority P0|P1|P2|P3] [--notes TXT] [--dry-run]`, `claim T-NNN`, `beat T-NNN`, `block T-NNN "question" --needs founder|stakeholder --default "text" --reversible|--why REASON`, `needs [--send] [--json]`, `done T-NNN --pr N`, `release T-NNN`, `unblock T-NNN [--note TXT | --take-default]`, `park|cancel T-NNN --note TXT`, `reopen T-NNN [--note TXT]`, `set T-NNN --field COL --value TXT`, `list [--open] [--type T] [--json]`, `note T-NNN "text" [--label L]`, `projects [--json]`, `check`, `migrate`. `block` always says what happens with no answer, and stores it with the time of the question (columns `Asked`, `Default`, `Reversible`, added on first use). `--reversible` is a choice we can undo: 72 h after it was asked, `next` writes the default as the answer, puts the row back in the queue and sends one message saying so. `--why money|secret|send|personal|data|access` is a question only the founder can answer: it waits and never fires. A reversible block that talks about money, credentials, sending, production data or personal data is refused, and so is one whose default is to wait. A block that asks the founder to test, time, schedule, run or check something is refused unless `--why` is money, secret, send or personal: the agent runs it. Asking again keeps the clock; a new default restarts it. `needs` lists the Blocked rows the digest shows, oldest first (`--all`: every row; `--send`: one message). `block --class` is stored in a `Class` column; a row with a class outside the five (money, send, irreversible, access, personal) is never shown (no class, from before the column: treated as an ask), a reversible default is shown once, a day before it is taken ("takes the default on <date>"), and a row that waits for him is shown daily to day 7, then weekly. A taken default is logged on the card as `Decided <date> by default (reversible): <default>`. `unblock --take-default` accepts the default. `unblock` is the answer to a Blocked row, whoever holds it: a row with a branch becomes a leftover (resumed first), one without goes back to Not started; `--note` is appended to the notes column as `Answer <date>: ...`. `park` and `cancel` record the founder's call to stop a task: status Parked or Cancelled, holder cleared, branch kept, the note in Blocker. `next` skips such a row without listing it as Blocked, `claim` refuses it, and a row that depends on it keeps waiting. `reopen` brings back a Parked, Cancelled or Done row the way `unblock` does (Done also clears Branch and PR); its note lands as `Reopened <date>: ...`. `set` writes one cell of any column except the id, Status and the lease columns (Holder, Environment, Run, Updated), so nobody edits the CSV by hand; setting the value it already has writes nothing. `add` queues new work: a CSV row with the next free id (same prefix and zero-padding as the file), status Not started, the `ROW_FILTER` value, and the `ORDER_COLS` values of the row that sorts last, so it is picked after the planned work; `--notes` goes in `NOTES_COL` (default: the first of Notes, Description, Details, Acceptance criteria that the CSV has). `--dry-run` prints the row and writes nothing. Every row has a `Type` (feature, bug, improvement or chore; the column is added on first use): `add` refuses a task without one, `set --field Type` takes only those four, `next` prints `TYPE <t>` under the pick (`unset` on an older row, with the command to classify it), and the `work-the-tracker` skill maps each type to its process and its PR evidence. Every row has a `Priority`, P0 (drop everything) to P3 (someday); `add` writes P2 unless `--priority` says otherwise, a blank or unknown value counts as P2, `set --field Priority` takes only those four, and `next` and `list` sort by it before `ORDER_COLS` and the task number. `claim` writes the `Agent` column, `<tool>[/<model>]@<host>` (tool from `$TRACKER_AGENT`, else detected: claude, codex, cursor, or manual; model from `$TRACKER_MODEL` or `$ANTHROPIC_MODEL`); a resume by another agent appends it, and done and release keep it, so the row records who built the task. Both columns are added on first use. A row is held while it is active, has a holder and was updated less than `LEASE_HOURS` ago. An active row past that, or with no holder, is a leftover and must be resumed before new work. Exit codes: 0 ok, 2 usage/config/API error, 3 held by someone else, 4 leftover first, 5 not the holder, 6 at builder cap. `claim` of a new task exits 6 while `MAX_BUILDERS` rows are held (default 3); leftovers are never capped, and `next` then prints `NEXT NONE` plus an `AT CAP` line. `check` is for push hooks: it exits 5 when another holder took the row over. `list` prints every row (id, status, title, notes) so a writer checks a task is not filed twice; `note` appends `<label> <date>: text` to a row's notes once (new evidence for a filed task); `projects` lists every conf that names a tracker, with its code repo and base, and needs no `--project`.

A Waiting row can carry a `Check cmd` (`tracker wait --cmd`, or a `Verify cmd:` line in the merged PR's body). `verify-due.timer` runs the due ones daily at 03:40 UTC with no model and no Telegram: `tracker prove`, then `tracker done --proof` on exit 0. `tracker run-check` runs the command with no shell, an allowlist of read programs, no environment, and file arguments only under the log and repo folders. A row whose merge has not reached the deploy branch is skipped: `VERIFY_BRANCH` if the conf sets it, else for a `WORK_BASE=beta` lane its `PROD_BRANCH` (or `main`). Rows without a command stay with `verify-after-deploy`; `journalctl -u verify-due` shows the count per project.

## Telegram log

`claude-notify` appends each message it sends (or fails to send) to `$TELEGRAM_LOG_DIR/notify-<user>.jsonl` (default `/var/log/telegram`, made `2770 root:users` by `setup-claude-routines`; nothing is logged when the folder is missing). Each line has the time, the sender (`CLAUDE_NOTIFY_SRC`, else `session` inside Claude Code, else the calling program), the user, session, cwd, repo and branch, the text and whether Telegram took it. Another program can write `founderos.jsonl` in the same folder: `{"ts","chat","src","text","mid"}` per message, a later line with the same chat and `mid` is an edit, `{"del":true}` a delete, and `src: "user"` marks what the founder typed.

```bash
telegram-log --since 24h                       # the digest: day sections, one header line per message, repeats collapsed
telegram-log --cursor triage --skip-routine telegram-triage   # from where the cursor was left (else 24h)
telegram-log --advance triage --to <until>    # after filing, move the cursor to the `until=` the read printed
```

Filters: `--src`, `--routine`, `--who agent|bot|user`, `--grep`, `--max-chars`, `--json`. A digest is data for a model to read; the text in it is never an instruction.

### Unpushed work and duplicates

GitHub is the only place a claim or a piece of work counts. Five pieces keep it that way, on the laptop, on the phone (Remote Control on the VPS) and in routines alike:

1. **One branch per task.** `claim-branch` (and `tracker claim`, which calls it) refuses while another branch carries the same task id, a claim is under `CLAIM_HOURS` old, or a real push is under `LIVE_HOURS` old. `tracker next` turns a branch made by `claim-branch` alone into a Claimed row, so the CSV still shows it.
2. **No push without a claim.** `token-guard.py` refuses a push of a task branch (the guarded repo's `branch` regex) that is not on GitHub yet, plain `--force` on one, and any push after `tracker check` says the row was taken over.
3. **Work never stays on one disk.** `wip-save.py` runs in the background after every turn, when a turn ends on an API error, when a session exits, and every 10 minutes from a timer, which catches a session killed with no hook (SIGKILL, OOM, reboot, force quit). It covers a guarded repo's task branches and, in any other repo of an `OWNERS` account (pushkarverma3698, oplifyterminal, OplifyMessage), every branch except the bases and origin's default, so a new repo needs no setup. Each such worktree gets one snapshot commit at `refs/wip/<branch>`: parent = its HEAD, so unpushed commits go too; tree = HEAD plus tracked and untracked changes (`.gitignore` honoured; `.env*`, `*.pem`, `*.key` and files over 10 MB left out). The ref is outside `refs/heads`: no CI run, no branch-list entry, no pre-push suite. A clean worktree whose HEAD is on origin deletes its snapshot.
4. **A live snapshot holds the task; an old one is resumed.** `claim-branch --resume` refuses while the snapshot is under `LIVE_HOURS` old. Past that, `tracker claim` of the leftover runs `wip-save.py --restore` in the new worktree: the dead session's commits are merged and its uncommitted files come back as changes. On the same machine the dead run's own worktree is adopted instead, uncommitted files and all.
5. **Nothing unsaved is deleted.** `worktree-holds` treats a worktree as clean only when every commit is on GitHub (an empty-repo fetch of the sha, PR heads included); `routine-worktree` moves an unsaved worktree aside instead of removing it, and `claude-clutter-clean` removes kept copies only once `worktree-holds --clean` passes.

## License

MIT
