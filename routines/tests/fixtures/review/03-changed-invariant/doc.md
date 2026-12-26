---
task: T-103
project: demo
repo: demo
base: BASE_SHA
risk: normal
size: small
by: claude/opus@laptop
---

# T-103: Reject blank strings in parse_price

## Problem
On 2026-12-20, 3 empty inputs raised confusing messages in parse_price.

## Files
- `fmt.py:parse_price`

## Done when
1. `parse_price("  ")` raises `ValueError("empty price")`.
2. Real path: `python3 -c "import fmt; assert fmt.parse_price('3.50') == 3.5"` exits 0.

## Tests
- Failing first: `parse_price("  ")` lacks explicit empty-price check before change.
- Gate: `python3 -c "import fmt; assert fmt.parse_price('3.50') == 3.5"`

## Must refuse
- Blank or whitespace-only text in `parse_price`.

## Must not change
- `format_price` keeps two decimal places (e.g. `format_price(3.5) == "3.50"`).

## Decisions
- Keep `float(text)` parsing for non-empty input.

## Out of scope
- Locale-specific decimal separators.

## Output format
- One PR with the change and its test.

## Tools and sources
- The code named under Files.

## Evidence
- Seen on the real run.
