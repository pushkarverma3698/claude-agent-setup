# Sourced by the laptop-side tools. Loads your private settings from $AGENT_SETUP_ENV
# (default ~/.config/claude-agent-setup/env), a bash fragment such as:
#   AGENT_RULES_HOST=my-vps                  # ssh host the installers write to (required by them)
#   AGENT_OVERLAY_DIR=~/private/agent-overlay   # your routine confs, job prompts, extra scripts
#   NOTIFY_ENV_SRC=/srv/app/.env             # VPS file holding TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
#   GH_AUTHOR=your-github-login              # routine-verdict: whose PRs count as routine PRs
# Variables already set in the environment win over the file.
_agent_env_file="${AGENT_SETUP_ENV:-$HOME/.config/claude-agent-setup/env}"
if [ -r "$_agent_env_file" ]; then
  _agent_env_keep=$(export -p)
  # shellcheck disable=SC1090
  set -a; . "$_agent_env_file"; set +a
  eval "$_agent_env_keep"
fi
unset _agent_env_file _agent_env_keep
AGENT_OVERLAY_DIR="${AGENT_OVERLAY_DIR:+${AGENT_OVERLAY_DIR/#\~/$HOME}}"
need_host() { [ -n "${AGENT_RULES_HOST:-}" ] || { echo "${0##*/}: set AGENT_RULES_HOST (ssh host) in ${AGENT_SETUP_ENV:-~/.config/claude-agent-setup/env}" >&2; exit 64; }; }

# fresh_or_die <dir> <path>...: exit 65 unless <path>s (relative to <dir>) match the remote default branch, with
# nothing uncommitted or untracked. 2026-11-30: an installer run from a checkout on an old branch removed two live
# routines from the VPS. A dir outside git is skipped; ROUTINES_ALLOW_UNMERGED=1 installs a branch on purpose.
fresh_or_die() {
  local dir=$1; shift
  [ -z "${ROUTINES_ALLOW_UNMERGED:-}" ] || return 0
  git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  git -C "$dir" fetch --quiet origin 2>/dev/null || echo "${0##*/}: WARNING: git fetch failed in ${dir/#$HOME/~}; comparing with the last fetch" >&2
  local base; base=$(git -C "$dir" rev-parse --abbrev-ref origin/HEAD 2>/dev/null) || base=origin/main
  local off; off=$( { git -C "$dir" diff --name-only "$base" -- "$@"; git -C "$dir" ls-files --others --exclude-standard -- "$@"; } 2>&1 | sort -u)
  [ -n "$off" ] || return 0
  echo "${0##*/}: ${dir/#$HOME/~} differs from $base, so this would install unmerged or stale files:" >&2
  printf '  %s\n' $off | head -20 >&2
  echo "  Run it from a checkout of $base (git switch --detach $base), or set ROUTINES_ALLOW_UNMERGED=1 to install this branch on purpose." >&2
  exit 65
}
