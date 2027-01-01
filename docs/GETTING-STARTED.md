# Getting started

What this gives you: Claude Code agents that pick tasks from a tracker, build them on a server overnight, open reviewed PRs, merge them on green CI and tell you on Telegram only when they need you. You steer from your phone: the Claude app for live sessions, a Telegram bot for sign-ins, questions and status.

This page takes a new owner from nothing to the first routine run. Each step ends with a check. `agent-doctor` runs all the checks at once.

## What you need

| | |
|---|---|
| Server | Ubuntu 22.04 or newer with systemd, 2 vCPU and 8 GB RAM (4 GB works for one routine at a time), 40 GB disk, ssh with a key |
| Laptop | macOS or Linux with `git`, `python3`, `jq`, `gh` and Claude Code; `gitleaks` optional |
| Claude | one to three Claude subscriptions (Pro or Max). Each is a profile: `main`, `alt`, `alt2` |
| GitHub | the repos the agents work on, and a `gh` login with `repo` and `workflow` scopes on the server |
| Telegram | a bot from @BotFather and your own Telegram user id (@userinfobot tells you) |

## 1. Laptop

```bash
git clone https://github.com/pushkarverma3698/claude-agent-setup ~/claude-agent-setup && cd ~/claude-agent-setup
./install-laptop
```

It installs the hooks, the skills and the `tracker` tools, and registers the hooks in `~/.claude/settings.json` (an existing file keeps its settings; a backup is written first). Then set `AGENT_RULES_HOST` in `~/.config/claude-agent-setup/env` to your server's ssh host name.

Check: `./agent-doctor --laptop` shows no FAIL.

## 2. Server

From the laptop, with `AGENT_RULES_HOST` set (step 1) and passwordless `sudo` for your ssh user on the server:

```bash
CLAUDE_PROFILES="main alt alt2" ./setup-vps --dry-run   # lists every write, changes nothing
CLAUDE_PROFILES="main alt alt2" ./setup-vps
```

It builds, and on a second run leaves alone: the `claude-agent` user (groups `users`, `systemd-journal`), `/etc/sudoers.d/claude-agent-ops` (checked with `visudo` first), `claude.slice` (memory and CPU caps for every session), `/opt/agent-rules` (hooks, skills, git hooks and your rules as `CLAUDE.remote.md`), one Claude profile per name with its `settings.json`, the native `claude` and a git identity for `claude-agent`. Your rules come from `--rules <file>`, else `~/.agents/AGENTS.md`, else `examples/AGENTS.example.md`. It does not touch swap, sysctl or journald. On the server itself use `AGENT_RULES_HOST=local`.

Then, once, on the server:

```bash
sudo -iu claude-agent gh auth login
```

Sign each Claude profile in once (`main` uses `~/.claude`; `alt` and `alt2` use `~/.claude-alt` and `~/.claude-alt2`):

```bash
sudo -iu claude-agent claude                                   # main: /login, then /exit
sudo -iu claude-agent env CLAUDE_CONFIG_DIR=/home/claude-agent/.claude-alt claude
```

Later sign-ins happen from Telegram (`/login`, step 4).

Check: `./agent-doctor --server` passes "user claude-agent", "claude-agent in group users", "claude for claude-agent", "claude.slice", "server hooks", "sudoers claude-agent-ops" and "profile <name> settings".

## 3. Your private overlay

Your routines, prompts and Telegram settings stay out of this repo, in a folder of your own:

```bash
mkdir -p ~/agent-overlay && cp -R examples/claude-routines ~/agent-overlay/
echo 'AGENT_OVERLAY_DIR=~/agent-overlay' >> ~/.config/claude-agent-setup/env
```

Edit `~/agent-overlay/claude-routines/routines.env`: set `NOTIFY_TZ` to your time zone and uncomment `AGENT_BOT=1`.

Set `CLAUDE_PROFILES` in `routines.env` to name the accounts on your server (default `"main alt alt2"`). With one Claude subscription, set `CLAUDE_PROFILES="main"` so `setup-claude-routines` enables only `claude-bgd@main` and stops unused idle daemons. Each entry is `<name>` or `<name>:<harness>` (`claude` by default, or `agy`; names match `[a-z0-9-]+`, e.g. `CLAUDE_PROFILES="main alt alt2 g1:agy"`). `main` keeps `~/.claude` and every other profile uses `~/.claude-<name>`; `agy` entries are listed by `agent-accounts` only and no daemon is started for them yet.

## 4. Telegram

Put the bot token and your user id in a file on the server that only root reads, for example `/root/telegram.env`:

```
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=<your user id>
```

and point the installer at it: `echo 'NOTIFY_ENV_SRC=/root/telegram.env' >> ~/.config/claude-agent-setup/env`. The installer copies only those two keys to `/etc/claude-notify.env`. With `AGENT_BOT=1` it also starts `agent-bot`, which answers in your private chat:

- `/login` signs a Claude profile on the server in again: tap the account, open the link, paste the code. The bot deletes your code message at once.
- `/status` shows each account's sign-in and the last result of every routine.
- Questions from the trackers arrive as cards with buttons; tap an answer or reply to the card.

Only one program may read a bot's messages. If another bot already uses this token, leave `AGENT_BOT` unset.

## 5. Install on the server

```bash
./routine-policy --install
./setup-claude-routines
```

Check: `./agent-doctor` shows no FAIL; send `/status` to your bot.

## 6. Onboard a repo

In Claude Code on the laptop, say "onboard owner/repo" (the `onboard-repo` skill), or run it yourself:

```bash
./routine-new owner/repo beta "02:00" --prod-branch main --promote tap --dry-run
./routine-new owner/repo beta "02:00" --prod-branch main --promote tap
```

It creates the integration branch, a private tracker repo, the guard rules and the routine's two skills. Then write the job contract it prints (the local test gate and the PR body) and add your first task:

```bash
tracker add --project <name> --type feature "What to build" --notes "Done when: ..."
```

Check: the routine runs at the set time, or now with `ssh <host> sudo -n systemctl start claude-routine@<name>`. Its report arrives on Telegram.

## 7. Phone sessions

To drive the server from the Claude app, start a Remote Control server per profile and folder:

```bash
./setup-vps --remote main:work      # or: ssh <host> sudo -n systemctl enable --now claude-remote@main:work
```

Open the Claude app, Remote Control, and pick the server. Sessions run as `claude-agent` under the same guards as the routines.

## Day to day

- Morning: one Telegram line per routine with what merged and what waits for you.
- A question arrives as a card only when it is one of five kinds: money, a message sent as you, an irreversible data change, access the agents lack, or a fact about you. Everything else the agents decide and write down on the task card.
- Sign-ins end about once a month: the daily check tells you, and `/login` fixes it from the phone.
- `./agent-doctor` from the laptop is the one health check.

## Known gaps

What is not covered yet is listed in `docs/LEFTOVERS.md`, each item with its tracker card.
