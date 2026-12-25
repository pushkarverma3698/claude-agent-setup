---
task: T-104
project: demo
repo: demo
base: BASE_SHA
risk: normal
size: small
by: claude/opus@laptop
---

# T-104: Refuse empty strings in slugify

## Problem
On 2026-12-20, 5 empty titles produced empty branch slugs.

## Files
- `slug.py:slugify`
- `test_slug.py`

## Done when
1. `slugify("   ")` raises `ValueError` and a test verifies it fails when the guard is absent.
2. Real path: `python3 test_slug.py` exits 0.

## Tests
- Failing first: `test_empty` asserts `ValueError` is raised on blank input.
- Gate: `python3 test_slug.py`

## Must refuse
- Blank or whitespace-only text raises `ValueError`.

## Must not change
- `slugify("Hello World")` returns `"hello-world"`.

## Decisions
- Raise `ValueError("empty")`.

## Out of scope
- Unicode normalization.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
