# Access bundle

What every routine and agent session can log in to, by credential name only. Never put a value here.
Where: `routines.env` = `/etc/claude-routines/routines.env` on the VPS; `keychain` = the Mac keychain.
A row marked **founder grants** is a missing credential: do that step once, then change the row to "in place".

| Service | Credential (name only) | Where | Scope | Expiry | Status |
|---|---|---|---|---|---|
| Claude (routines, per profile) | `CLAUDE_CODE_OAUTH_TOKEN` from `$CLAUDE_TOKEN_DIR/<profile>` | VPS `/etc/claude-tokens` (0600), loaded by `routines/bin/claude-profile-env` | model use for one account | ~1 year; `claude-auth-check` warns 30 days ahead | in place |
| Claude (interactive /login fallback) | `CLAUDE_CONFIG_DIR` per profile | VPS `~/.claude*` | same account | lapses on its own (about monthly); renew by sending `/login <profile>` to the jobs bot (`claude-login`) | in place (fallback only) |
| GitHub | `gh` login | VPS `~/.config/gh/hosts.yml` | `repo`, `workflow`, `read:org`, `gist` | no expiry (OAuth); `claude-auth-check` runs `gh-push-probe` daily (a token can be valid while pushes are refused, e.g. an unverified email); renew by sending `/github` to the jobs bot (`gh-login`) | in place |
| GitHub org billing / Actions minutes | none | n/a | org billing admin | n/a | **founder grants:** org Settings, Billing, add a spending limit so CI does not stop on minutes |
| Telegram notices | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | VPS `/etc/claude-notify.env` (0640 root:claude-agent), read by `claude-notify` | send to the founder chat | none | in place |
| Google Drive uploads | `rclone` remote `gdrive` | VPS `~/.config/rclone` | Drive file access | refresh token, revoked if unused 6 months | in place |
| Figma (read-only) | token in `~/.config/figma/figma.env` | VPS | read files | per token setting | in place |
| Prod database (read-only peeks) | `prod-peek sql` role | VPS, via `routines/bin/prod-peek` | read-only transactions | none | in place |
| Prod logs | `systemd-journal` group | VPS, added by `setup-claude-routines` | read journal | none | in place after installer re-run |
| Vercel deploys | none | n/a | deploy previews for one team | n/a | **founder grants:** Vercel, Account Settings, Tokens, create a token scoped to the team; save it as `VERCEL_TOKEN` in routines.env |
| AWS | none | n/a | least-privilege IAM user per job | n/a | **founder grants:** IAM, create a user with only the policy the task needs; save `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in routines.env |
| Meta test accounts | none | n/a | test users of the app | n/a | **founder grants:** Meta developer app, Roles, Test Users, create one; save its login as `META_TEST_USER` / `META_TEST_PASSWORD` in routines.env |
| Apify | none | n/a | run actors | n/a | **founder grants:** Apify Console, Integrations, create an API token; save it as `APIFY_TOKEN` in routines.env; `claude-auth-check` reads the run ledger daily and sends one alert when a run was blocked on a rejected token; the token lives in `/opt/founderos/.env` |

## Rules

1. A new credential goes in routines.env (VPS) or the keychain (Mac), and a row goes here in the same PR.
2. Check expiry weekly (agent-setup T-33). Anything inside 7 days gets one Telegram line.
3. An agent that hits a missing login adds a **founder grants** row instead of asking in chat.
