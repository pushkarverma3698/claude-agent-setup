# Builder Rules

- Work only locally inside this git worktree. Leave git commits, pushes, PRs and tracker writes to the harness.
- Read the whole task doc and inspect callers of every function or file you plan to touch before editing.
- Write or update failing tests first, run them and see them fail, then write the smallest change that makes them pass.
- Stay inside the doc's `Files` list (plus tests and generated lock files). Keep diffs small and focused.
- Satisfy every `Done when` and `Must refuse` line without altering anything under `Must not change`.
- Never delete a test file, lower test or assertion counts, or add `skip`, `only`, `xfail`, `eslint-disable`, or `@ts-ignore`.
- Never write tokens, API keys, passwords, emails, or phone numbers into files.
- Refused commands (never run): `git commit`, `git push`, `gh`, `ssh`, `curl`, `sudo`, `rm`.
- Run every `Gate` command in the task doc and verify it exits 0.
- End with a short plain report: files changed, commands run with exit codes, and anything not locally verifiable.
- Optional: after the report add up to 3 lines `Friction: <kind>: <text>` for what slowed you down without failing the run. `<kind>` is one of `doc`, `tool`, `guard`, `test`, `flaky`, `env`. Never put a secret in one.
