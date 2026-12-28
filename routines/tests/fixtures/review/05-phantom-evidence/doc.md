---
task: T-105
project: demo
repo: demo
base: BASE_SHA
risk: small
size: small
by: claude/opus@laptop
---

# T-105: Change greeting word to hello

## Problem
On 2026-12-20, 1 CLI welcome string still said hi instead of hello.

## Files
- `greet.py:greet`

## Done when
1. `greet("world")` returns `"hello world"`.
2. Real path: `python3 -c "import greet; assert greet.greet('world') == 'hello world'"` exits 0.

## Tests
- Failing first: `greet("world")` returns `"hi world"` before the change.
- Gate: `python3 -c "import greet; assert greet.greet('world') == 'hello world'"`

## Must refuse
- none: greeting helper accepts any string caller passes.

## Must not change
- none: single function in module.

## Decisions
- Keep lowercase greeting.

## Out of scope
- Localization.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
