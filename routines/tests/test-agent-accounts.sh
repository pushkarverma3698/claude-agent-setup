#!/bin/bash
# Tests routines/bin/agent-accounts and claude-profile-env with CLAUDE_PROFILES. No network, no root.
# Usage: bash routines/tests/test-agent-accounts.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AA="$HERE/../bin/agent-accounts"
PENV="$HERE/../bin/claude-profile-env"
T=$(mktemp -d); trap 'rm -rf -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }

run_aa() {
  local env_file="${TEST_ENV_FILE:-$T/nonexistent.env}"
  if [ "${TEST_UNSET_PROFILES:-0}" = 1 ]; then
    env -u CLAUDE_PROFILES AGENT_ACCOUNTS_ENV="$env_file" bash "$AA" "$@" >"$T/out" 2>"$T/err"
  else
    AGENT_ACCOUNTS_ENV="$env_file" bash "$AA" "$@" >"$T/out" 2>"$T/err"
  fi
  echo "$?"
}

# 1. Default (CLAUDE_PROFILES unset, env file missing)
rc=$(TEST_UNSET_PROFILES=1 run_aa)
want=$'main\tclaude\nalt\tclaude\nalt2\tclaude'
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "$want" ] && [ ! -s "$T/err" ] \
  && ok "default: no flag prints main, alt, alt2 with tab claude" \
  || bad "default no flag: rc=$rc out=$(cat "$T/out") err=$(cat "$T/err")"

rc=$(TEST_UNSET_PROFILES=1 run_aa --harness claude)
want=$'main\nalt\nalt2'
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "$want" ] && [ ! -s "$T/err" ] \
  && ok "default: --harness claude prints main, alt, alt2" \
  || bad "default claude: rc=$rc out=$(cat "$T/out")"

rc=$(TEST_UNSET_PROFILES=1 run_aa --harness agy)
[ "$rc" = 0 ] && [ ! -s "$T/out" ] && [ ! -s "$T/err" ] \
  && ok "default: --harness agy prints nothing and exits 0" \
  || bad "default agy: rc=$rc out=$(cat "$T/out")"

# 2. One account
rc=$(CLAUDE_PROFILES="main" run_aa)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = $'main\tclaude' ] \
  && ok "one account: no flag prints main<TAB>claude" \
  || bad "one account no flag: rc=$rc out=$(cat "$T/out")"

rc=$(CLAUDE_PROFILES="main" run_aa --harness claude)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "main" ] \
  && ok "one account: --harness claude prints main" \
  || bad "one account claude: rc=$rc out=$(cat "$T/out")"

# 3. Harness filter with mixed accounts
mixed="main alt alt2 g1:agy work-1:claude g2:agy"
rc=$(CLAUDE_PROFILES="$mixed" run_aa)
want=$'main\tclaude\nalt\tclaude\nalt2\tclaude\ng1\tagy\nwork-1\tclaude\ng2\tagy'
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "$want" ] \
  && ok "mixed: no flag lists all with harness" \
  || bad "mixed no flag: rc=$rc out=$(cat "$T/out")"

rc=$(CLAUDE_PROFILES="$mixed" run_aa --harness claude)
want=$'main\nalt\nalt2\nwork-1'
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "$want" ] \
  && ok "mixed: --harness claude lists only claude accounts" \
  || bad "mixed claude: rc=$rc out=$(cat "$T/out")"

rc=$(CLAUDE_PROFILES="$mixed" run_aa --harness agy)
want=$'g1\ng2'
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "$want" ] \
  && ok "mixed: --harness agy lists only agy accounts" \
  || bad "mixed agy: rc=$rc out=$(cat "$T/out")"

rc=$(CLAUDE_PROFILES="g1:agy" run_aa --harness claude)
[ "$rc" = 0 ] && [ ! -s "$T/out" ] \
  && ok "only agy: --harness claude prints nothing and exits 0" \
  || bad "only agy claude: rc=$rc out=$(cat "$T/out")"

# 4. Bad entries: stderr line, exit 2, nothing on stdout
for badval in \
  "main BadCase" \
  "main bad_name" \
  "main ../alt" \
  "main -dash" \
  "main alt:codex" \
  "main :claude" \
  "main alt:" \
  "main alt:claude:extra" \
  "main main" \
  "main *" \
  "   "; do
  rc=$(CLAUDE_PROFILES="$badval" run_aa --harness claude)
  [ "$rc" = 2 ] && [ ! -s "$T/out" ] && [ -s "$T/err" ] \
    && ok "bad entry rejected: '$badval'" \
    || bad "bad entry '$badval': rc=$rc out='$(cat "$T/out")' err='$(cat "$T/err")'"
done

rc=$(TEST_UNSET_PROFILES=1 run_aa --harness bogus)
[ "$rc" = 2 ] && [ ! -s "$T/out" ] && [ -s "$T/err" ] \
  && ok "bad --harness rejected with exit 2" \
  || bad "bad --harness: rc=$rc out='$(cat "$T/out")' err='$(cat "$T/err")'"

# 5. File versus env
cat >"$T/routines.env" <<'EOF'
NOTIFY_TZ=UTC
CLAUDE_PROFILES="solo g1:agy"
EOF

rc=$(TEST_UNSET_PROFILES=1 TEST_ENV_FILE="$T/routines.env" run_aa --harness claude)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "solo" ] \
  && ok "file: AGENT_ACCOUNTS_ENV supplies CLAUDE_PROFILES when env unset" \
  || bad "file claude: rc=$rc out=$(cat "$T/out") err=$(cat "$T/err")"

rc=$(TEST_UNSET_PROFILES=1 TEST_ENV_FILE="$T/routines.env" run_aa --harness agy)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "g1" ] \
  && ok "file: --harness agy reads from AGENT_ACCOUNTS_ENV" \
  || bad "file agy: rc=$rc out=$(cat "$T/out")"

rc=$(CLAUDE_PROFILES="env-wins" TEST_ENV_FILE="$T/routines.env" run_aa --harness claude)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = "env-wins" ] \
  && ok "env beats file when CLAUDE_PROFILES is set" \
  || bad "env vs file: rc=$rc out=$(cat "$T/out")"

echo 'NOTIFY_TZ=UTC' >"$T/no-profiles.env"
rc=$(TEST_UNSET_PROFILES=1 TEST_ENV_FILE="$T/no-profiles.env" run_aa --harness claude)
[ "$rc" = 0 ] && [ "$(cat "$T/out")" = $'main\nalt\nalt2' ] \
  && ok "file without CLAUDE_PROFILES falls back to default" \
  || bad "file without CLAUDE_PROFILES: rc=$rc out=$(cat "$T/out")"

echo 'CLAUDE_PROFILES="main bad:unknown"' >"$T/bad.env"
rc=$(TEST_UNSET_PROFILES=1 TEST_ENV_FILE="$T/bad.env" run_aa)
[ "$rc" = 2 ] && [ ! -s "$T/out" ] && [ -s "$T/err" ] \
  && ok "file with bad entry exits 2 with nothing on stdout" \
  || bad "bad file: rc=$rc out=$(cat "$T/out") err=$(cat "$T/err")"

# 6. claude-profile-env uses agent-accounts
out=$(CLAUDE_PROFILES="main work-1 g1:agy" AGENT_ACCOUNTS_ENV="$T/nonexistent.env" bash -c '
  export CLAUDE_CONFIG_DIR=/stale
  source "$1" main
  printf "main=%s\n" "${CLAUDE_CONFIG_DIR:-UNSET}"
  source "$1" work-1
  printf "work-1=%s\n" "${CLAUDE_CONFIG_DIR:-UNSET}"
' _ "$PENV" 2>"$T/penv.err")
rc=$?
[ "$rc" = 0 ] && [ "$out" = $'main=UNSET\nwork-1=/home/claude-agent/.claude-work-1' ] \
  && ok "claude-profile-env maps main to unset and work-1 to .claude-work-1" \
  || bad "claude-profile-env valid: rc=$rc out=$out err=$(cat "$T/penv.err")"

for rej in alt g1 bogus; do
  CLAUDE_PROFILES="main work-1 g1:agy" AGENT_ACCOUNTS_ENV="$T/nonexistent.env" \
    bash -c 'source "$1" "$2"' _ "$PENV" "$rej" >"$T/out" 2>"$T/err"
  rc=$?
  [ "$rc" = 64 ] && [ -s "$T/err" ] \
    && ok "claude-profile-env refuses unlisted/agy profile '$rej'" \
    || bad "claude-profile-env '$rej': rc=$rc err=$(cat "$T/err")"
done

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
