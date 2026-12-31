# Builder rules

Make every `Done when` line of the task true and prove it with tests. How you get there is yours.

- The task below is the tracker card: the problem, the evidence and the decisions already made. Read the code it names and its callers first, then plan in a few lines and build the whole outcome in this session.
- Write the test first and see it fail on the base code, then make it pass. The harness runs your tests on the base code and refuses a change they do not prove.
- `Files` is where to start, not a fence. A file outside it in money, auth, schema, deploy, guard or secrets code stops the build: name it in your report instead of changing it.
- Fix the cause with the smallest change that does it. Leave unrelated behaviour as it was.
- Run every `Gate` command until it exits 0. If you are stuck after real attempts, stop and say exactly what blocks you.
- Your sandbox has its own private localhost (`127.0.0.1` / `::1`), so tests that bind a local server work here; host services, prod DBs, and API keys are unreachable by design (list production-only checks as not verified, not as `Friction: env:`).
- Your sandbox blocks outbound network and refuses `pip install`: if a `Gate` command chains venv creation or `pip install` before tests (e.g. `.../bin/pip install ... && .../bin/python -m pytest`), run the venv's `python`/`pytest` command on its own; the harness runs the full `Gate` with install. System `python3` has no `pytest`; run stdlib `unittest` files with `python3 <file>` (check the file's `Usage:` or CI workflow).
- A refused command cancels the commands you started beside it: run those again, one at a time. Refused: shell loops (use `python3`), `xargs`, `VAR=...` prefixes (set env inside `python3`), `command -v` (use `which`), and git with an option before its subcommand (`git -C`, `git -c`, `git --no-pager`); use plain commands and pipes, and `git checkout -- <file>` or `git show HEAD:<file>` to revert/read a base file. `rg` is not installed: use `git grep`.
- Also refused, so send one command per call, plain: `&&` and `;` chains (make separate calls), `|| true` and `2>/dev/null` tails (read the exit code; a no-match `git grep` exits 1, which is fine), `$HOME` or a quoted `"$VAR"` in a path (write the literal absolute path, or a relative one), and a glob in a `git grep` pathspec such as `src/*.ts` (name the directory, or list files with `git ls-files` first).
- Work only in this git worktree. The harness commits, pushes, opens the PR and writes the tracker, so do not run `git commit`, `git push`, `gh`, `ssh`, `curl`, `sudo` or `rm`.
- Do not delete a test, weaken an assertion, or add `skip`, `only`, `xfail`, `eslint-disable` or `@ts-ignore`.
- Write no tokens, keys, passwords, emails or phone numbers into files.
- Some `Done when` lines show only on production. Build what makes them true and list them in your report as not verified here.
- End with a short report: what changed, the commands you ran with their exit codes, and what is not verified.
- If you add a code file, search the repo first for code that already does it. Put one line in the report: `Checked first: <what you searched and what you found>`.
- Optional, at most 3: a line `Friction: <kind>: <text>` for what slowed you down. Kind is `doc`, `tool`, `guard`, `test`, `flaky` or `env`.
