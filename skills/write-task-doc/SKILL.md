---
name: write-task-doc
description: Use before starting a build task or handing a card to a builder. Writes the per-task spec doc with `task-doc new` and validates it with `task-doc check` so missing refusal rules and invariants are caught before code is written.
---

# Write a task doc

Both real faults in a 10-build comparison came from the card: it never said what must be refused or what must not change, and every test passed. Write the doc before touching code.

## Outcome, not steps (locked 2026-12-21, docs/LOOP-STANDARD.md)

The doc hands the builder an outcome, never a procedure. `Done when` says what is true when it is finished; `Tests` names the tests that prove it, written so they fail on the base; `Must refuse` and `Must not change` are the hard limits. `Files` is a starting map, not a fence: builders may change other files, except risky ones (money, auth, schema, deploy, guards, secrets), which must be listed. Never write numbered build steps. Prefer one card per outcome: club small related fixes into one doc rather than three.

## When to write one

Write one for every code task before the first edit or builder dispatch. Skip it only when the founder explicitly waives it for a one-line typo.

## Order of thinking

1. **Reproduce the problem.** Run the read-only repro or failing command. Record the measured number and `YYYY-MM-DD` date.
2. **Read the code at `base`.** Use `git show <base>:<path>`. List each file and symbol you will touch; mark new files `(new)`.
3. **Find callers.** Grep for every symbol you plan to change across the repo.
4. **Fill `Must refuse` and `Must not change` from those callers.** Name invalid inputs/states that must be rejected and existing contracts that must stay identical.
5. **Write `Done when` on the real path.** Numbered list; at least one line starts with `Real path:` and gives the end-to-end check and target.
6. **Check it.** Run `task-doc new T-n --project P --repo DIR --title TEXT`, fill every section, then run `task-doc check FILE --repo DIR` until exit 0.

## Risk and size

- `risk`: `small` (isolated, easy revert), `normal` (default), or `risky` (money, login, tenant, schema, deploy, guards).
- `size`: `small`, `normal`, or `large` (over about 300 changed lines).
- `none`, `n/a`, `-` or `TODO` alone fails. `none: <reason, 15+ chars>` passes only in `Must refuse`, `Must not change`, `Decisions` and `Out of scope`.
- Never include tokens, keys, phone numbers or emails (except `noreply@` / `example.com`).

## Example

```markdown
---
task: T-42
project: acme-api
repo: acme/acme-api
base: 1234567890abcdef1234567890abcdef12345678
risk: normal
size: small
by: planner
---
# T-42: Preserve retry idempotency key
## Problem
On 2026-12-20, 0 of 12 retried POST /orders calls kept the idempotency key.
## Files
- `src/orders.py:retry_order`
- `tests/test_orders.py` (new)
## Done when
1. Real path: POST /orders retry returns 200 and reuses the order id across 3 retries.
2. Blank key returns 400.
## Tests
- Failing first: `test_retry_keeps_key` fails on base.
- Gate: `python3 -m unittest tests/test_orders.py`
## Must refuse
- Missing or whitespace-only `Idempotency-Key` header returns 400.
## Must not change
- GET /orders response shape and status codes stay unchanged.
## Decisions
- Keep key TTL at 24h to match the existing store (reversible).
## Out of scope
- Backfilling keys for orders created before 2026-12-20.
```

## Limits

`task-doc check` verifies form only: headings, dates, numbers, paths and symbols at `base`, placeholders and secret patterns. The writer answers for the content.
