# Budget envelopes (T-86)

A monthly cap per paid service, set once by the founder. Agents spend inside it without asking and stop at it.

Where: `/etc/claude-routines/budgets.md` on the VPS (private, next to the routine confs; never in this public repo).
`claude-routine` copies its table rows into every run's prompt. No file or no rows = every paid call stays a money question.

Format: one markdown table, header row first.

| service | monthly cap | owner card |
|---|---|---|
| example-api | USD 20 | founderos-jobs T-123 |

Rules for agents:
- Inside the cap: spend, and write the amount on the owner card.
- At or over the cap: stop that spend, say so in the run report, and `tracker block --class money` the card.
- A service not in the table: ask (money).
