## Project facts ({{NAME}})
Written by routine-new on {{DATE}}; edit it in the overlay (`claude-routines/{{NAME}}.facts.md`), then run setup-claude-routines. The `project-run` and `project-task` skills read it; the repo's AGENTS.md / CLAUDE.md bind the code (ignore their branch sections).

| key | value |
|---|---|
| repo | `-R {{REPO}}` (write it out in every `gh` call); VPS clone /home/claude-agent/work/{{DIR}} |
| queue | `tracker next --project {{NAME}}`; the tracker is the only queue, a row's acceptance criteria are the spec |
| integration branch (cut from `origin/{{BASE}}`; PRs and merges go there) | `{{BASE}}` |
| production branch (only the promotion PR reaches it) | `{{PROD}}` |
| CI check that boots the app | {{BOOT_LINE}} |
| local gate | the commands CI runs (`.github/workflows/*.yml`, the repo's CLAUDE.md / README); NOT YET WRITTEN: name them exactly here |
| new work | `tracker add --project {{NAME}} "<title>" --type feature\|bug\|improvement\|chore --notes "<criteria: what done looks like>"` |

- Branches (override the repo's files): `{{BASE}}` = integration, `{{PROD}}` = production. Never push to `{{PROD}}`; it changes only through the promotion PR (`project-run` step 4, `PROD_BRANCH` and `PROMOTE` from the conf).
- Promotion `{{BASE}}` -> `{{PROD}}`: one ready PR `chore: promote {{BASE}} YYYY-MM-DD`, as a merge commit, never squashed. Skipped when `{{BASE}}` is `{{PROD}}`.
- Merge into `{{BASE}}`: squash, `gh pr merge <n> -R {{REPO}} --squash --delete-branch --match-head-commit <sha>`.
- Deploy check: `gh run list -R {{REPO}} -b {{PROD}} -L 3 --json name,conclusion,headSha,url`; a red run after a promotion is the first thing the next run fixes.
- Boot check (only while the table says "none yet"): task 1 is a builder adding one CI job that builds the app, starts it and gets a success answer; file it with `tracker add` first, then add `VERDICT_CHECKS=("{{REPO}}|<check name>")` to the routine conf.
- Telegram wording: plain words; say what now works, or why work is stuck. Line 2 `Needs you: <n> — …`.
- Builder facts (paste into Lead notes): none yet; add the repo's test, secret and port rules here.
