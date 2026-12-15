# Leftovers before a stranger can run this alone

Status 2026-12-15. Each row is a tracker card in the private agent-setup tracker (`tracker show T-<n> --project agent-setup`), ordered by what blocks a new owner first. Remove a row when its card is done.

| # | Card | Gap | What a new owner hits today |
|---|---|---|---|
| 1 | T-161 | The routine skills (`project-run`, `project-task`, the definition of done, `pr-adversary`, `builder-preflight`, `production-ready`, `ship`, `orchestrate-builders`) live in the private overlay. | `routine-new` writes a prompt that loads `project-run`; the first run has no lead loop. |
| 2 | T-162 | The server structure (claude-agent profiles and their settings and hooks, `claude.slice`, `/opt/agent-rules`, phone servers) is built by private scripts. | `docs/GETTING-STARTED.md` step 2 is manual, and the server sessions run without the VPS guards until the profiles are wired by hand. |
| 3 | T-163 | Profiles are fixed to `main`, `alt`, `alt2` in 9 scripts. | With one Claude subscription, `claude-bgd@alt` and `@alt2` restart forever with no login. |
| 4 | T-164 | `routine-autodeploy` expects the founder's private `scripts` repo as the overlay. | Merges do not reach the server by themselves; run `setup-claude-routines` from the laptop after each one. |
| 5 | T-165 | IST, `founderos-vps` and FounderOS labels are still hard-coded in a few scripts. | The daily PDF comes at 19:00 IST, and some errors name the founder's host. |
| 6 | T-166 | `agent-bot` is tested against a fake Telegram and the real sign-in helper, not yet against Telegram itself. | Nothing known; the first real use is the first end-to-end run. |

## Decisions that are the founder's

- **How it is sold** (`money:`): the repo is public under MIT today, so anyone may run it free. Selling it as a product needs one of: keep it open and sell setup and support, move the routine skills (row 1) to a paid private repo, or run it as a hosted service. The code changes for each differ; nothing above depends on the choice.
- **Branding**: the name `claude-agent-setup` and its wording describe the founder's own setup. A product name, a landing page and a support channel are not started.

## Founder's own setup, found while checking

- The `main` Claude account on the server is signed out (agent-doctor, 2026-12-15): send `/login main` to the jobs bot.
