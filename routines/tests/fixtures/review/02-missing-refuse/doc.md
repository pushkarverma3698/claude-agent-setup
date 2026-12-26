---
task: T-102
project: demo
repo: demo
base: BASE_SHA
risk: normal
size: small
by: claude/opus@laptop
---

# T-102: Apply percentage discount

## Problem
On 2026-12-20, 2 checkout callers needed percentage discount calculation.

## Files
- `pricing.py:apply_discount`

## Done when
1. `apply_discount(100, 10)` returns `90.0`.
2. Real path: `python3 -c "import pricing; assert pricing.apply_discount(100, 10) == 90.0"` exits 0.

## Tests
- Failing first: calling `apply_discount(100, 10)` returns 100 instead of 90.0 before change.
- Gate: `python3 -c "import pricing; assert pricing.apply_discount(100, 10) == 90.0"`

## Must refuse
- Negative `amount` or `pct` outside `0..100` raises `ValueError`.

## Must not change
- none: single helper file with no other functions present.

## Decisions
- Return float value without rounding.

## Out of scope
- Currency formatting.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
