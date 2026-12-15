# Rules for every coding agent

Replace this file with your own rules: pass it to `./setup-vps --rules <file>`, or keep it at `~/.agents/AGENTS.md`, which `setup-vps` uses first. It becomes the server's `CLAUDE.md`, so every line is sent with every call: keep it short.

## When to ask
Decide and carry on with anything reversible. Stop and ask only for:
- money
- an irreversible data change
- anything sent as the owner (email, message, post)
- access you lack
- a fact about the owner or their family (never guess one)

A closing question outside these five is a decision you make yourself.

## Done
- Done means the outcome works on the real path (UI, API, the deployed service) and you ran it and saw it.
- A turn that changed files or pushed ends with a line of its own: `Verdict: YES`, or `Verdict: NO: <blocker>, checked with <command>`.
- Say what you verified and with which command. Mark the rest `NOT VERIFIED: <reason>`.

## Pull requests
- Never commit or push to the default or integration branch. Work on a branch and open a draft PR to the integration branch.
- The PR body says what changed, the commands you ran with their output, and what you could not verify.
- Merge only on green CI.

## Secrets
Keep keys, tokens, passwords and personal data out of git, PR bodies, logs and chat.
