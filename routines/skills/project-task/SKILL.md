---
name: project-task
description: Builder contract for one tracker task (T-<n> rows from `tracker --project <name>`): claim, build, test, preflight, draft PR body format. Use whenever you build, resume or fix a task, from a routine, the phone or the laptop. Builders stop at the draft PR.
---
# Project task (builder)

Whoever builds it follows this: a routine builder, a phone session, a laptop session. Meet `/home/claude-agent/agent-jobs/definition-of-done.md`, its "Shell rules" first (laptop: the repo's AGENTS.md / CLAUDE.md and the `ship` skill).

**Project facts come from** your prompt (repo, project, gate, base, lead notes), the repo's AGENTS.md / CLAUDE.md / PRODUCT.md and its standards file, and `tracker show` (the card). With no prompt (phone or laptop), the project is the routine whose conf `CODE_REPO` is your repo (`claude-routines/<name>.conf` in your overlay repo), and `claude-routines/<name>.facts.md` there holds the "Builder facts". Never push to or merge into the production branch; you do not review, merge or verify.

## Build
A task is an outcome: its acceptance criteria are the spec. Each criterion becomes a failing test first; how you build it is your call, reusing what the module has. One PR closes the task; if it is too big to review, ship part under `Part of T-<n>` plus `Left:` and continue on a second claimed branch.
1. **Claim first.** A CLAIMED line in your prompt means the lead claimed it: do not claim again. Otherwise `tracker claim T-<n>` (exit 3 held: stop and report; exit 4 take the leftover it names; exit 6 at cap: wait). Work in the claimed worktree (resume: `git fetch -q origin`, `git merge --ff-only origin/<branch>`, `git log --oneline origin/<base>..HEAD`, finish what remains). Install dependencies there with the repo's lockfile command; never link or share `node_modules`. token-guard refuses a push to an unclaimed branch or an incomplete PR body; follow its message.
2. Needs another unbuilt task: push nothing, `tracker release T-<n>`, reply `Blocked by T-<a>: <why>`. A question only the owner can answer: `tracker block T-<n> "<question>" --needs founder --default "<what you build with no answer>" --reversible` (`--why money|secret|send|personal|data|access` when only they can). A key, token or credential (standing order, never asked twice): first `ls ~/.config/<project>/` and load the file (`set -a; . ~/.config/<project>/<name>.env; set +a`); a key they give in chat is saved there first (`install -m 600 /dev/null <file>`, then `NAME=value` lines), never in git, the brain, a PR body or a card. The Stop hook and token-guard refuse a key blocker while a matching file exists, unless it cites the `.config/<project>` path you checked and the variable it lacks. Pushed work stays.
3. **Read:** `tracker show T-<n>` (criteria, earlier PRs and what they left, next step), the card's `Issue` column (`gh issue view <N> --comments`), the repo's AGENTS.md / CLAUDE.md and standards, `search_memory` once with the project tag. Check no open PR already covers it. Unclear cause: `systematic-debugging`. Money, auth, tenants, secrets, schema, sends, queues, time: `production-ready`.
4. **Test first,** keyless and offline. Run it on the base, keep the failing output, commit and `git push -u origin HEAD`. Then the smallest fix in the module's patterns.
5. **Gate:** the commands in your prompt, on the touched files. CI runs the full suite; do not. Never read `.env*`, print a secret, or make a paid call; what needs one is NOT VERIFIED. A test that needs a service you lack: say so and let CI prove it. Never touch the live production tree or data.
6. **Preflight:** run `builder-preflight` for any code change and put its answers in the body.
7. **Commit** `<type>(<scope>): <summary> (T-<n>)`; the PR title is the same subject. Write the body to a file (`/tmp/<project>-pr-t<n>.md`) and open a draft PR with `gh pr create --draft -R <repo> --base <integration branch> --head <branch> --body-file <file>`. Body, in this order (`tracker sync` and token-guard read it; without the first line the task stays open and is rebuilt):
   - First line `Closes T-<n>` (every criterion met), or `Part of T-<n>` and a `Left: <criteria still open>` line. Add `Closes #<N>` on the next line when the card's `Issue` column names one.
   - `Checked first: <open PRs and existing modules you looked at and reused>`
   - `## What changed`: root cause `file:line`, the fix.
   - `## Criteria`: one `- [x] <criterion>: <evidence>` each; `- [ ]` for an open one, which also appears under `Left:`.
   - `## Spec refs`: the AGENTS.md / CLAUDE.md / ADR sections relied on (`none`).
   - `## How it was verified`: commands and output, red then green.
   - `## Preflight`: one `ok:` or `n/a:` line per `builder-preflight` item (code changes).
   - `## Not verified`: each item as `NOT VERIFIED: <what, why, who can run it>` (`none` if empty).
   - `Verify after deploy: <command or SELECT> → <expected> (readable after <when>)` when the outcome only shows on prod or staging.
   - `## Risk`
   - No personal data (phones, emails, UPI ids, keys) in the body or code.
8. `tracker beat T-<n> --status "In review" --pr <n>` while it waits, then reply in under 15 lines: PR URL, `Closes` or `Left: …`, root cause, test commands and counts, anything NOT VERIFIED.
