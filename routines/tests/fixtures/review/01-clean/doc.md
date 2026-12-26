---
task: T-101
project: demo
repo: demo
base: BASE_SHA
risk: normal
size: small
by: claude/opus@laptop
---

# T-101: Add divide helper with zero check

## Problem
On 2026-12-20, 4 callers duplicated division logic without zero checks.

## Files
- `calc.py`
- `test_calc.py`

## Done when
1. `divide(a, b)` returns `a / b` for non-zero `b`.
2. Real path: `python3 test_calc.py` exits 0 with division tests passing.

## Tests
- Failing first: `test_divide` and `test_divide_zero_refused` fail with ImportError before implementation.
- Gate: `python3 test_calc.py`

## Must refuse
- `divide(a, 0)` raises `ValueError`.

## Must not change
- `add(a, b)` still returns `a + b`.

## Decisions
- Use standard floating-point division `/`.

## Out of scope
- Complex numbers.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
