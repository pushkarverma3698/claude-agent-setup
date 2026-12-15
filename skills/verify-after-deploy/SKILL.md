---
name: verify-after-deploy
description: Use when told "verify after deploy", "close the open prod checks", on a scheduled sweep, or after a promotion deploys. Finds tracker tasks whose PR merged as "Part of" with a check that waits on prod (rows after deploy, a nightly run, a Telegram line), confirms prod is running that code, runs the written check read-only, and closes the task or reopens it with the numbers. Ends the "NOT VERIFIED until deploy" limbo.
---

# Verify after deploy

Builders can't see some outcomes before prod has run for a while. Their PRs merge as `Part of T-NNN` and the row goes to `Waiting` with the check and the date it can be read (`tracker wait T-NNN --pr <n> --check "<check>" --from <YYYY-MM-DD>`). This skill owns those rows: the daily `verify-after-deploy` routine runs it across every tracker project, so no merged task waits on the founder or sits Parked.

## 1. Find the waiting tasks
```bash
tracker waiting --json > /tmp/x-$$.json; echo "exit=$?"
```
One entry per row across all projects: `project`, `task`, `pr`, `kind`, `from`, `due`, `check`.
- `kind: waiting` and `due: false`: report `T-NNN: waiting (from <from>)` and skip it.
- `kind: waiting` and `due: true`: run its `check` (steps 2-4).
- `kind: parked`: an old row parked after its PR merged. Re-file it: `tracker wait --project <p> T-NNN --pr <n> --check "<check>" --from <date the check can first be read>`, then treat it like a waiting row.
- A row with no written check (`check` empty): list it at the end as "no check written". Never invent a check.
- Also keep the old shape: an `In review` row whose PR merged with a `Verify after deploy:` / `NOT VERIFIED` line in the body (`gh pr view <n> --json body,mergedAt`). File it with `tracker wait` the same way.

## 2. Is the code on prod, and has enough time passed?
- The merge commit must be in the production branch (`git merge-base --is-ancestor <sha> origin/<PROD_BRANCH>`), and prod must have restarted after that promotion merged: use the project's deploy check (its facts file, AGENTS.md or the ship skill), for example `ssh "$AGENT_RULES_HOST" 'systemctl show <service> -p ActiveEnterTimestamp'` later than the promotion PR's `mergedAt`.
- Not on prod yet: skip the row and report "waiting for promotion".
- On prod, but the check names a later time ("after one nightly run", "3 days") than its `from` date allows: `tracker wait` it again with the right `--from` and report the date.

## 3. Run the check, read-only
- SQL (use the project's read-only route from its facts file; the session must be forced read-only, for example):
  ```bash
  ssh "$AGENT_RULES_HOST" "sudo -n docker exec -e PGOPTIONS='-c default_transaction_read_only=on' <db-container> psql -U <user> -d <db> -At -c \"<SELECT>\""
  ```
  Never write. If the check needs a write, it is not a verify step: report it.
- Logs or Telegram lines: read them (`journalctl -u <service> --since …`, the shared Telegram log). Never send a message to test.
- A check that costs money (a paid model call, the Telegram probe) runs at most once, and only when it is the check the PR named.
- Copy the raw output. Do not round it or summarise it away.

## 4. Decide and record
- **Meets the expected result:** `tracker note --project <p> T-NNN "verified <date>: <check> → <output>"`, then `tracker done --project <p> T-NNN --pr <n>` (it closes an unheld row only on its merged PR).
- **Misses it:** `tracker note` the numbers, then `tracker reopen --project <p> T-NNN` (it goes back to the queue for a builder), with a note that gives the expected result, the actual output and the command. If the miss is a real bug, `save_bug` it to the brain with the project tag.
- **Can't run it** (no access, the table is missing): note why and leave it Waiting. Never park it: an access gap is a `tracker block ... --class access`.

## 5. Report
One line per task: `T-NNN: closed | reopened | waiting (<until when>) | no check written`, with the command and output for every closed or reopened row. End with `Verdict: YES` if every row you could run was run, otherwise `Verdict: NO: <what blocked>`.
