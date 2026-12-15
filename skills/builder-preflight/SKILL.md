---
name: builder-preflight
description: Run before opening or un-drafting any PR that changes code, as a builder (Claude, a Sonnet subagent, a routine run). Lists the bug classes reviewers keep fixing by hand and makes the builder prove each one is absent in the PR body, so the review passes in one round. Not needed for docs-only or config-value changes.
---

# Builder preflight

Every item below was found by a reviewer after the builder said "done". Each one cost a fix round. Answer every item in the PR body under `## Preflight`, one line each: `ok: <evidence>` or `n/a: <why>`. An item without an answer counts as a fail.

## 1. Errors stay local: one failure cannot kill the process or stop a batch
A promise fired without `await` (`void handler(req, res)`, `.then()` with no `.catch`, an event listener that is `async`) must catch its own rejection. Where the entry point exits on an unhandled rejection, one aborted HTTP request stops the whole service.
In a loop over cards, rows, tokens or calls, one bad or hung item must not stop the rest: catch per item (`try/catch`, `allSettled`, a timeout per call).
Evidence: name each un-awaited call you added and the line that catches it; for a batch, the per-item catch and a test with one failing item among good ones. If the repo has a lint or architecture gate that checks the first part, run it too.

## 2. New env vars are documented
Every new `process.env.X` (or config key) is in `.env.example` and, if prod needs it, in the prod env script. CI goes red for this.
Evidence: `git diff origin/<base> -- .env.example` shows the key.

## 3. New behaviour that acts on the outside world is off by default
A new path that sends, applies, posts, charges or writes prod data sits behind a flag that is off by default, with a test that proves the off state leaves the old behaviour unchanged (a path that reached auto-send with no flag is the classic miss).
Evidence: the flag name, its default, and the test name.

## 4. Claim first, side effect second
Write the idempotency claim (DB row, insert-first key) before the external call, and the audit row only after real success. Doing the side effect first (or recording intent before the claim) sends twice on retry.
Evidence: the order, as file:line for the claim and then for the call.

## 5. Temporary failure is not a verdict, and every retry has a stop
A timeout, 5xx, 429 or network error must not be stored as a permanent result ("no link found", "not eligible", "done"). Keep it retryable, but bounded: every retry, poll and cache needs a stop (backoff with a cap, a stop state once the thing can no longer change, a max size or TTL).
Evidence: what a transient error leaves behind in the DB, the test that covers it, and the bound on each retry, poll or cache you added.

## 6. The test is red for the right reason
Run the new test against the base's non-test files and see it fail on the bug, not on a typo in a fake (a TypeError in a fake is the usual cause). If the repo has a red-green script, use it: it prints both runs.
Evidence: paste the red line (with the assertion message) and the green line.

## 7. Numbers still add up
When you add a count to a scoreboard, digest or metric, check it against its neighbours: a subset can never be larger than its set ("confirmed" above "sent" is the classic miss). If a new kind of row lands in a table that existing counts read, check every reader.
Evidence: the invariant you checked and the reader list (`grep` for the table or column).

## 8. Every reader of a new field or state was checked
`grep` for each new column, enum value, status string or flag across `src/` and `scripts/`. A state that a reader does not know about is treated as something else.
A mapper or transform between two shapes (API row to DB row, card to brief) keeps every field the source had; a dropped field is a silent bug.
Evidence: the grep and what each hit does with the new value; for a mapper, the test that round-trips a full source row.

## 9. The prod check is written down
If the outcome can only be seen on prod (rows after a nightly run, a Telegram line), write the exact check now as a `Verify after deploy:` line in the PR body: the command or SELECT, the expected result, and the earliest time it can be read (for example "after the 06:00Z sweep on the day after deploy"). The `verify-after-deploy` skill runs it later, and it can only run what is written.

## 10. A new entry point goes through the same gates as the old ones
A new command, route, button, webhook, cron, CLI flag or MCP tool must pass the permission and approval gates the existing ones pass (auth, risk limit, approval queue, read-only rule). Skipping one was the most common review fix.
Evidence: name the gate it hits as file:line and the test that an unauthorised caller is refused, or prove no gate applies.

## 11. Input is parsed at the boundary, output is escaped
Every new input (request, callback, message, env value) is validated where it enters: non-number, empty, oversize, unicode or invisible characters, a request that was closed or dropped. Every new output into HTML, Markdown or Telegram is escaped and split under the length limit.
Evidence: the parse line per input and the test for its bad cases; for output, the escape and split.

## Then
Read your diff once more as the reviewer would (pr-adversary's lens), push, and open the PR. If any item failed, fix it first. Don't explain it away in the body.
