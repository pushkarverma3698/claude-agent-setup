# PRODUCT — claude-agent-setup

Read at step 0 by every builder of this repo. Cite it in `Decided:` lines ("Decided … per PRODUCT.md: <rule>").
Drafted 2026-12-08 by Claude (agent-setup T-88); the founder corrects it once, then it is the rule.

## Who it is for
One founder running several products with coding agents on a laptop plus one VPS, three Claude accounts,
mostly from a phone. Second, and growing (founder, 2026-12-15: "we will be selling that automation to other people"):
a new owner who installs it from `docs/GETTING-STARTED.md` without FounderOS and without the founder's private overlay.
A change that only works with the founder's private files is not done; `docs/LEFTOVERS.md` lists what still is.

## The one outcome metric
Merged, reviewed PRs per week across the routine repos, with zero founder questions outside the 5 ask classes
(money, a send as him, an irreversible data change, access an agent lacks, a fact about him).

## Done looks like
- A routine picks a task, builds, reviews, merges on green CI and closes the card with no founder touch.
- A failure reaches him once, as one Telegram line with the fix, not as a repeated alert.
- A merged change is live on the VPS within one sync, and a check says so when it is not.
- A new owner gets from a clone to a first routine run with `install-laptop`, the guide and `agent-doctor` showing 0 FAIL.

## Non-goals
- No UI or dashboard. Telegram and the tracker are the interface.
- No support for other cloud hosts or other agent CLIs beyond what exists.
- No new long-running daemons where a timer will do.

## Decided defaults
- Fail closed for guards (a missing rule refuses), fail open for briefs and notices (never block a session).
- One Telegram per distinct problem; markers stop repeats.
- Sonnet builds, Opus reviews and designs (T-77).
- Scripts are bash with a test file under `routines/tests/` or `claude-remote-hooks/test-*.sh`; no network in tests.
- Prefer extending an existing script or check over a new one.
- Reversible choices are made by the agent and written on the card as `Decided … (reversible)`.
