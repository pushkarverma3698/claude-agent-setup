#!/bin/bash
# agent-doctor against a temp HOME (after install-laptop) and a fake server (AGENT_RULES_HOST=local, fake systemctl, id
# and sudo, a fake sign-in socket). Checks it passes a healthy setup, names each fault with its fix, exits 1 only on a
# FAIL, and never prints a Telegram key. No network. Usage: bash routines/tests/test-agent-doctor.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$HERE/../.."
T=$(mktemp -d)
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
H="$T/home"; mkdir -p "$H" "$T/bin" "$T/routines" "$T/agent/.local/bin"
env -u CLAUDE_CONFIG_DIR -u AGENT_SETUP_ENV HOME="$H" bash "$REPO/install-laptop" >/dev/null 2>&1 || bad "install-laptop failed"
printf 'AGENT_RULES_HOST=local\n' >"$H/.config/claude-agent-setup/env"
printf '#!/bin/bash\nexit 0\n' >"$T/agent/.local/bin/claude"; chmod +x "$T/agent/.local/bin/claude"
echo 'SCHEDULE="03:00"' >"$T/routines/demo.conf"
# the setup-vps pieces: hooks, sudoers file, and a settings.json per profile (alt links to main's, as setup-vps builds it)
mkdir -p "$T/rules/hooks/token_guard"; : >"$T/rules/hooks/token_guard/__init__.py"; printf '#!/bin/sh\n' >"$T/rules/hooks/token-guard.py"; chmod +x "$T/rules/hooks/token-guard.py"
: >"$T/sudoers"; mkdir -p "$T/agent/.claude" "$T/agent/.claude-alt"
echo '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"/opt/agent-rules/hooks/token-guard.py"}]}]}}' >"$T/agent/.claude/settings.json"
ln -s "$T/agent/.claude/settings.json" "$T/agent/.claude-alt/settings.json"
printf 'TELEGRAM_BOT_TOKEN=123:SECRETTOKEN\nTELEGRAM_CHAT_ID=42\n' >"$T/notify.env"
cat >"$T/bin/systemctl" <<'EOS'
#!/bin/bash
case "$1" in
  is-active) [ "$3" = claude-login.socket ] && [ -z "${FAKE_SOCKET_DOWN:-}" ] ;;
  is-enabled) [ -z "${FAKE_TIMER_OFF:-}" ] || [ "$3" != "pr-watch.timer" ] ;;
  show) [ -z "${FAKE_NO_SLICE:-}" ] && echo loaded || echo not-found ;;
  list-units) [ -z "${FAKE_FAILED:-}" ] || echo "routine-sweep.service loaded failed failed x" ;;
esac
EOS
printf '#!/bin/bash\n[ "$1" = -nG ] && echo "claude-agent ${FAKE_GROUPS:-users}" || echo "uid=1001(claude-agent)"\n' >"$T/bin/id"
printf '#!/bin/bash\nexit 1\n' >"$T/bin/sudo"
for t in gh claude; do printf '#!/bin/bash\nexit 0\n' >"$T/bin/$t"; done
chmod +x "$T/bin/"*
SOCK="$T/login.sock"
python3 - "$SOCK" <<'PY' &
import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(8)
while True:
    c, _ = s.accept(); c.recv(4096)
    c.sendall((json.dumps({"event": "status", "accounts": [
        {"profile": "main", "loggedIn": True, "loginExpiresAt": "2999-01-01T00:00:00Z", "email": "x@example.invalid"},
        {"profile": "alt", "loggedIn": False, "loginExpiresAt": None, "email": None}]}) + "\n").encode()); c.close()
PY
SRV=$!; disown $SRV 2>/dev/null || true
trap 'kill $SRV 2>/dev/null; rm -r -- "$T"' EXIT
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -S "$SOCK" ] && break; sleep 0.2; done

doc() { env HOME="$H" PATH="$T/bin:$PATH" DOCTOR_ROUTINES="$T/routines" DOCTOR_NOTIFY_ENV="$T/notify.env" DOCTOR_LOGIN_SOCK="$SOCK" \
  DOCTOR_AGENT_HOME="$T/agent" DOCTOR_AGENT_RULES="$T/rules" DOCTOR_SUDOERS="$T/sudoers" "$@" bash "$REPO/agent-doctor" >"$T/out" 2>&1; echo $?; }

rc=$(doc)
grep -q '^PASS  hooks registered' "$T/out" && grep -q '^PASS  guard blocks a push to main' "$T/out" && grep -q '^PASS  Telegram keys' "$T/out" \
  && grep -q '^PASS  account main  *signed in until 2999-01-01' "$T/out" && ok "a healthy setup passes each check" || bad "healthy: $(cat "$T/out")"
[ "$rc" = 1 ] && grep -q '^FAIL  account alt' "$T/out" && grep -q 'fix: send /login alt to your bot' "$T/out" \
  && ok "an ended sign-in fails with the /login fix" || bad "ended account rc=$rc: $(grep alt "$T/out")"
grep -q '^WARN  agent-bot' "$T/out" && grep -q 'warning' "$T/out" && ok "agent-bot off is a warning, not a failure" || bad "agent-bot line: $(grep agent-bot "$T/out")"
! grep -q 'SECRETTOKEN' "$T/out" && ok "no Telegram key in the output" || bad "token printed"

grep -q '^PASS  claude.slice' "$T/out" && grep -q '^PASS  server hooks' "$T/out" && grep -q '^PASS  sudoers claude-agent-ops' "$T/out" \
  && grep -q '^PASS  profile main settings' "$T/out" && grep -q '^PASS  profile alt settings' "$T/out" && ok "a healthy server passes the setup-vps checks" || bad "setup-vps checks: $(grep -E 'slice|hooks|sudoers|profile' "$T/out")"

rm "$T/agent/.claude-alt/settings.json"; echo '{"hooks":{}}' >"$T/agent/.claude-alt/settings.json"
rm "$T/rules/hooks/token-guard.py"; rm "$T/sudoers"
rc=$(doc FAKE_NO_SLICE=1)
for want in 'FAIL  claude.slice' 'FAIL  server hooks' 'FAIL  sudoers claude-agent-ops' 'FAIL  profile alt settings  *token-guard.py is not registered'; do
  grep -q "$want" "$T/out" || bad "setup-vps fault not named: $want"
done
[ "$(grep -c 'fix: setup-vps' "$T/out")" -ge 4 ] && grep -q '^PASS  profile main settings' "$T/out" && ok "each missing setup-vps piece fails with setup-vps as the fix" || bad "setup-vps fixes: $(grep -c 'fix: setup-vps' "$T/out")"
: >"$T/sudoers"; printf '#!/bin/sh\n' >"$T/rules/hooks/token-guard.py"; chmod +x "$T/rules/hooks/token-guard.py"
ln -sf "$T/agent/.claude/settings.json" "$T/agent/.claude-alt/settings.json"

rc=$(doc FAKE_SOCKET_DOWN=1 FAKE_GROUPS=wheel FAKE_TIMER_OFF=1 FAKE_FAILED=1 DOCTOR_LOGIN_SOCK="$T/none.sock")
for want in 'FAIL  sign-in socket' 'FAIL  accounts  *the sign-in helper did not answer' 'FAIL  claude-agent in group users' 'not enabled: pr-watch' 'FAIL  failed units  *routine-sweep.service'; do
  grep -q "$want" "$T/out" || bad "fault not named: $want"
done
[ "$rc" = 1 ] && ok "server faults are each named with a fix" || bad "faults rc=$rc"

printf 'AGENT_BOT=1\n' >"$T/routines/routines.env"
rc=$(doc); grep -q '^FAIL  agent-bot  *AGENT_BOT=1 but not running' "$T/out" && ok "AGENT_BOT=1 with the bot down fails" || bad "agent-bot on: $(grep agent-bot "$T/out")"
rm "$T/routines/routines.env"

# T-271: an account whose claude cannot be resolved fails, naming the account.
mv "$T/agent/.local/bin/claude" "$T/agent/.local/bin/claude.off"
rc=$(doc); [ "$rc" = 1 ] && grep -q "^FAIL  claude for account main  *claude cannot be resolved" "$T/out" \
  && ok "an account with no claude fails, naming it" || bad "no claude rc=$rc: $(grep -i 'claude for' "$T/out")"
mv "$T/agent/.local/bin/claude.off" "$T/agent/.local/bin/claude"
rc=$(doc); grep -q '^PASS  claude for account main' "$T/out" && ok "an account with claude passes" || bad "claude pass: $(grep -i 'claude for' "$T/out")"

# T-266: a build-task lane with no GATE= fails; one with GATE=, and a claude lane without, pass.
printf 'RUNNER=build-task\nGATE='"'"'bash t.sh'"'"'\n' >"$T/routines/good.conf"
printf 'RUNNER=build-task\n' >"$T/routines/nogate.conf"
printf 'REPO=x\n' >"$T/routines/claudelane.conf"
GATEENV="DOCTOR_TASK_DOC=$REPO/routines/bin/task-doc DOCTOR_SWITCH=$REPO/routines/bin/routine-switch SWITCH_CONF_DIR=$T/routines SWITCH_FILE=$T/switch.json"
rc=$(doc $GATEENV); [ "$rc" = 1 ] && grep -q '^FAIL  build-task lanes have GATE=  *no usable GATE= in the conf of: nogate$' "$T/out" \
  && ok "a build-task lane with no GATE= fails, naming it" || bad "no-gate rc=$rc: $(grep -i gate "$T/out")"
rm "$T/routines/nogate.conf"
rc=$(doc $GATEENV); grep -q '^PASS  build-task lanes have GATE=' "$T/out" && ok "build-task lanes with GATE= pass" || bad "gate pass: $(grep -i gate "$T/out")"
rm "$T/routines/good.conf" "$T/routines/claudelane.conf"

rm "$H/.claude/hooks/guard-bash.sh"
rc=$(doc); [ "$rc" = 1 ] && grep -q 'FAIL  hook files  *missing: guard-bash.sh' "$T/out" && grep -q 'install-laptop' "$T/out" \
  && ok "a missing hook fails with install-laptop as the fix" || bad "missing hook rc=$rc: $(grep hook "$T/out")"
rc=$(doc AGENT_SETUP_ENV="$T/none.env" AGENT_RULES_HOST=)
grep -q 'FAIL  server host  *AGENT_RULES_HOST unset' "$T/out" && ok "no server host is named" || bad "no host: $(cat "$T/out")"
[ "$(doc --laptop >/dev/null; grep -c '== server' "$T/out")" = 0 ] && ok "--laptop skips the server" || bad "--laptop ran the server"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
