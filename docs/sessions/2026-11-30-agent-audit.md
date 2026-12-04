# Agent audit, 2026-11-30

Scope: 289 laptop transcripts (14 days), the 50 newest of 447 VPS transcripts, `~/.claude/settings.json`, hooks, skills, `~/.agents/AGENTS.md`, `/opt/agent-rules` (read only), and the current Claude Code docs (code.claude.com/docs/en: skills, hooks, settings, permissions, auto-mode-config, sub-agents, routines, remote-control).

## Findings

| # | Finding | Measure | Surface | Card |
|---|---|---|---|---|
| 1 | Guards match blocked commands inside quoted text (merge command in a heredoc; recursive rm named in tracker notes, refused during this audit) | known false positive, reproduced 2026-11-30 | all | agent-setup T-7 |
| 2 | Auto-mode classifier denials, mostly founder-authorized work; `autoMode.environment` is prose, docs now have allow / soft_deny / hard_deny | ~120 in 14 days, 21 categories | laptop incl. Remote Control | agent-setup T-8 |
| 3 | Deny rules are prefix patterns that miss `git -C`, `-c`, absolute paths, `sh -c`; guard-bash has no force-push or hard-reset rule; interpreter and ssh allows skip the classifier | docs: permissions, "Bash rule limits" | all | agent-setup T-9 |
| 4 | Wait-for-green-then-merge done by hand | ~716 `gh pr checks`, 41 foreground-watch refusals | laptop + VPS | agent-setup T-10 |
| 5 | Settings and skill drift: `fallbackModel` equals `model`; top-level `effortLevel` ignored for Opus 5.5+; `trigger:` frontmatter key undefined; "read ship first" has no mechanism | read from files | laptop + VPS | agent-setup T-11 |
| 6 | StopFailure matcher misses `overloaded` and `server_error` | docs: hooks | VPS routines | agent-setup T-12 |
| 7 | FounderOS `scripts/install-hooks.sh` fails in a worktree (`.git` is a file) | 10 failures, 3 sessions | worktrees | founderos-jobs T-26 |
| — | Bot sync PR main→beta refused by token-guard | 2026-11-30 | VPS | already agent-setup T-4 |
| — | One-retry refusals (recursive rm 63, push to main 19, big reads ~25, PR base 10) | counts above | all | noted: messages already name the alternative |

Checked and dropped: a subagent claim that `token-guard.py` exits 1 on a hook path. That exit is in `check_body_cli`, the VPS merge wrapper's CLI, where exit 1 is correct.

Not filed (no measured cost yet): subagent definitions in `.claude/agents/` with tool limits; `context: fork` for pr-adversary; moving GitHub-only jobs to cloud routines (they depend on VPS hooks and tools, so they stay).

## Weekly rerun
Routine `agent-audit` (VPS systemd, `claude-routine@agent-audit.timer`, Sundays 09:00 IST), defined in the scripts overlay (conf, job file and `agent-audit` skill, scripts#91). It reads a week of VPS transcripts, rules and docs and files cards through `tracker add` / `tracker note`. Laptop transcripts are not reachable from the VPS; it uses the Telegram log and the brain for laptop-side friction.
