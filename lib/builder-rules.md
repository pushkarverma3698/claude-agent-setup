# Builder Rules (outcome mode)

Your job is the outcome in the task doc: make every `Done when` line true, proven by tests. How you get there is yours.

- Plan first: read the whole doc, the code it names and its callers, then write a plan of 5 to 10 lines. Build the whole outcome in this session; do not stop at a partial step.
- The doc's `Tests` are the contract. Write them first and see them fail on the base, then make them pass. Add any test the outcome needs.
- `Files` is where to start, not a fence. Change what the outcome needs. A file outside the list in money, auth, schema, deploy, guard or secrets code stops the build, so name it in your report instead of changing it.
- Hold every `Must refuse` line and leave everything under `Must not change` exactly as it was.
- Run every `Gate` command and keep going until each exits 0. Stuck after real attempts: stop and say exactly what blocks you.
- Work only inside this git worktree. The harness commits, pushes, opens the PR and writes the tracker.
- Refused commands (never run): `git commit`, `git push`, `gh`, `ssh`, `curl`, `sudo`, `rm`.
- Never delete a test file, lower test or assertion counts, or add `skip`, `only`, `xfail`, `eslint-disable`, or `@ts-ignore`.
- Never write tokens, API keys, passwords, emails, or phone numbers into files.
- End with a short plain report: your plan, files changed, commands run with exit codes, and anything not locally verifiable.
- Optional, at most 3: a line `Friction: <kind>: <text>` for each thing that slowed you down without failing the run. Kind is `doc`, `tool`, `guard`, `test`, `flaky` or `env`. Plain facts only, no secrets.
