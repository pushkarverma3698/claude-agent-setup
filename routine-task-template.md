---
name: {{NAME}}-task
description: {{REPO}} task contract: claim, build steps, PR body format and merge rules. Use whenever you build, resume, review or merge a {{NAME}} task (T-ids from `tracker --project {{NAME}}`), from the routine, the phone or the laptop.
---
# {{NAME}} task contract (every session)

Written by routine-new on {{DATE}}; edit it in the overlay (`routines/skills/{{NAME}}-task/SKILL.md`), then run sync-agent-rules. Every {{NAME}} task follows this skill, whoever builds it. Meet /home/claude-agent/agent-jobs/definition-of-done.md, its "Shell rules" first (laptop: the repo's CLAUDE.md / AGENTS.md and the `ship` skill).

| key | value |
|---|---|
| repo | `{{REPO}}` (`-R` it in every `gh` call); VPS clone `/home/claude-agent/work/{{DIR}}` |
| base | `{{BASE}}`. Never push to `{{PROD}}`; it changes only through a promotion PR |
| queue | `tracker next --project {{NAME}}`; a row's acceptance criteria are the spec |
| branch | `feat/t<n>-<slug>`, cut by `tracker claim` from `origin/{{BASE}}` |
| local gate | the commands CI runs (`.github/workflows/*.yml`, the repo's CLAUDE.md / README), touched files only, one call per command |
| new work | `tracker add --project {{NAME}} "<title>" --type feature\|bug\|improvement\|chore --notes "<criteria: what done looks like>"` |

## Build
A task is an outcome: each acceptance criterion becomes a failing test first; how you build it is your call. One PR closes the task; only if it is too big to review, ship part under `Part of T-<n>` plus `Left:` and continue on a second claimed branch.
1. Claim first. A lead's CLAIMED line in your prompt means it is claimed: do not claim again. Otherwise `tracker claim --project {{NAME}} T-<n>`; exit 3 = held: stop and report; exit 4 = take the leftover it names; exit 6 = at cap: wait. Work in the claimed worktree (resume: `git fetch -q origin && git merge --ff-only origin/<branch>`). Needs another unbuilt task: push nothing, `tracker release --project {{NAME}} T-<n>`, reply `Blocked by T-<a>: <why>`. A question only the founder can answer: `tracker block --project {{NAME}} T-<n> "<question>" --needs founder --default "<what you will build with no answer>" --reversible` (or `--why money|secret|send|personal|data|access`).
2. `tracker show --project {{NAME}} T-<n>`: the card. Read the repo's CLAUDE.md / AGENTS.md, `search_memory` (project "{{DIR}}") once, check no open PR covers it. Unclear cause → skill `systematic-debugging`. Money, sends, schema, auth, concurrency → skill `production-ready`.
3. Regression test first (no network, no keys); run it on the base and keep the failing output. Commit and `git push -u origin HEAD`. Then the smallest fix in the module's patterns.
4. Local gate. Never read `.env*` files, never print a secret, no paid calls; anything that needs a key goes under `## Not verified`.
5. Commit `<type>(<scope>): <summary> (T-<n>)`; the PR title is the same subject. Open it as a draft into `{{BASE}}` from your branch with `--body-file <file>`. The body, in this order (`tracker sync` and token-guard read it):
   - First line `Closes T-<n>`, or `Part of T-<n>` plus `Left: <criteria still open>`.
   - `Checked first: <what you searched: open PRs, existing modules>`.
   - `## What changed`: root cause `file:line`, the fix.
   - `## Criteria`: one `- [x] <criterion>: <evidence>` per criterion.
   - `## How it was verified`: commands and output (red then green).
   - `## Not verified`: what did not run and why (`none` if empty).
   - `## Risk`
   No personal data (phones, emails, keys) in the body or code.
6. `tracker beat --project {{NAME}} T-<n> --status "In review" --pr <n>`, then reply in under 15 lines: PR URL, `Closes` or `Left: …`, root cause, test commands and counts, anything not verified.

## Merge (the {{NAME}} lead, or a session the founder asked to merge)
1. `gh pr view <n> -R {{REPO}} --json baseRefName,headRefOid,body`: base is `{{BASE}}`, the body has every part of Build step 5. Keep the head SHA.
2. All required checks green on that SHA (`gh pr checks <n> -R {{REPO}}`, nothing failing or pending).
3. `gh pr ready <n> -R {{REPO}}`, then squash-merge it with `--delete-branch --match-head-commit <sha>`.
4. `tracker done --project {{NAME}} T-<n> --pr <n>` (not for `Part of`), then `git worktree remove <path>`.
Promotion `{{BASE}}` → `{{PROD}}`: the lead opens `chore/promote-<date>` and marks it ready; pr-automerge merges it on green CI with a merge commit. Nobody squashes it.
