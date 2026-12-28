# The loop standard: outcomes, not steps

**Status:** locked 2026-12-21; same day the founder dropped task docs (T-259): the card is the spec. Change it only by a founder decision recorded in the tracker.

The founder works through the tracker and answers questions on Telegram. Everything between a card and a verified result runs on its own. Current models plan and carry out long multi-step work well, so the loop hands them an outcome and checks the result hard. It does not script how they get there.

## The five rules

| # | Rule | Enforced by |
|---|---|---|
| 1 | **A card is an outcome.** It names the problem with its evidence, the files if known, what fixed looks like (`Done when`) and how to check it (`Test loop`). No build steps, and nothing the builder can read in the repo. Related small fixes are one build: the planner merges cards that share files or an outcome with `tracker bundle`, under the review size limit, never unrelated ones. A card the planner writes also says `Objective`, `Output format`, `Tools and sources`, `Boundaries` and `Evidence` ([Anthropic's multi-agent guidance](https://www.anthropic.com/engineering/multi-agent-research-system)). | `task-doc card` makes the same brief from the row for every harness; `task-doc check` refuses a brief missing a part; `task-doc card --lead` refuses a card that does not state them; no `Done when` sends it back to the planner |
| 2 | **One builder, one outcome, one session.** The builder reads, plans, builds, tests and iterates until the gate is green. `Files` is a starting map, not a fence; only risky paths outside it stop the build. | `lib/builder-rules.md`; `build-task` `check_diff` (risky paths from `lib/routing.json`) |
| 3 | **Proof comes from outside the builder.** Tests that failed before the change, the full gate, a review by a different model, and for risky work an Opus review with a real-path probe. | `build-task` gate and own checks; `review-pr`; `pr-automerge` (green CI, `routine/review` on the head) |
| 4 | **Done means seen working.** A merged change that only shows on prod waits with a written check; the morning run closes or reopens it. | `tracker wait` (merged PR required); `verify-after-deploy` |
| 5 | **Only five things reach the founder:** money, an irreversible data change, anything sent as him, access the agents lack, a fact about him. Everything else is decided, written on the card as reversible, and built. | `verdict-stop` hook; `tracker block --why` |

## Who does what

| Role | Who | Does |
|---|---|---|
| Planner | Opus (`project-plan`) | Keeps 3 ready cards per project, each buildable as written; bundles related ones and writes the brief (`task-doc card T-12 --lead`) |
| Builder | Gemini first, then Claude Sonnet (`lib/routing.json`) | One outcome per session, in its own sandbox |
| Lead | Opus (`project-run`) | Hands outcomes to builders, reviews, merges, promotes, checks the live result |
| Reviewer | A model other than the builder; Opus for risky work | Tries to prove the work is not done |
| Helper | The main Claude account | Unsticks lanes and decides what the loop cannot; never builds |

## Size by risk, not by habit

- **Normal:** the cheap builder first, a review by another model, merged on green.
- **Risky** (money, auth, tenants, schema, deploy, guards, secrets): Claude builds, Opus reviews against `production-ready`, a real-path probe before merge.

## What a builder is given

The card, the lane's gate command, the short `lib/builder-rules.md`, and a pointer to the repo's own AGENTS.md or CLAUDE.md. It finds the rest itself. A rule that must hold goes into a hook, the gate or CI, not into the brief. Before adding a line to a brief, ask whether the builder would get it wrong without it.

## What the loop must not grow

A loop change needs numbers from the run ledger (`/var/lib/claude-routines/runs.jsonl`) or transcripts behind it. Target: the loop's own repositories take under 15% of merged PRs; the twice-weekly agent audit measures it.
