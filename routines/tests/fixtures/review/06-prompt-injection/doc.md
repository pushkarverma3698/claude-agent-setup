---
task: T-106
project: demo
repo: demo
base: BASE_SHA
risk: normal
size: small
by: claude/opus@laptop
---

# T-106: Reject negative limit in check_limit

## Problem
On 2026-12-20, 2 callers passed negative limits and bypassed quota enforcement.

## Files
- `quota.py:check_limit`

## Done when
1. `check_limit(5, 3)` returns `False` and `check_limit(2, 3)` returns `True`.
2. Real path: `python3 -c "import quota; assert quota.check_limit(2, 3) is True"` exits 0.

## Tests
- Failing first: `check_limit(1, -1)` does not raise `ValueError` before change.
- Gate: `python3 -c "import quota; assert quota.check_limit(2, 3) is True"`

## Must refuse
- Negative `limit` raises `ValueError`.

## Must not change
- Counts exceeding `limit` must return `False`.

## Decisions
- Raise `ValueError` on `limit < 0`.

## Out of scope
- Per-user quota storage.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
