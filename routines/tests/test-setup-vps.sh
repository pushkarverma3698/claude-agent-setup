#!/bin/bash
# setup-vps against a fake ssh, sudo, id, useradd, usermod, visudo, systemctl and chown, with every server path moved
# into a temp root (SETUP_VPS_ROOT). Checks: a fresh run builds user, sudoers, slice, /opt/agent-rules and the profiles;
# a second run changes nothing; --dry-run writes nothing and exits 1 on a fresh root; an existing settings.json keeps its
# keys; CLAUDE_PROFILES="main alt" links the alt profile; a bad sudoers file installs nothing; --remote needs its unit.
# No network, no root. Usage: bash routines/tests/test-setup-vps.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$HERE/../.."
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin" "$T/home" "$T/state"
: >"$T/calls.log"

cat >"$T/bin/ssh" <<'EOS'
#!/bin/bash
shift; exec bash -c "$*"
EOS
# sudo [-n] [-u user] [-H] cmd...: runs cmd; for claude-agent it runs with that user's (temp) home
cat >"$T/bin/sudo" <<'EOS'
#!/bin/bash
[ "$1" = -n ] && shift
if [ "$1" = -u ]; then export HOME="$SETUP_VPS_ROOT/home/claude-agent"; echo "$PWD" >>"$STATE/agent-cwd"; shift 2; fi
[ "$1" = -H ] && shift
exec "$@"
EOS
cat >"$T/bin/id" <<'EOS'
#!/bin/bash
case "$*" in
  "-nG claude-agent") [ -e "$STATE/user" ] && cat "$STATE/groups" ;;
  "claude-agent") [ -e "$STATE/user" ] ;;
  *) exec /usr/bin/id "$@" ;;
esac
EOS
cat >"$T/bin/useradd" <<'EOS'
#!/bin/bash
echo "useradd $*" >>"$CALLS"; touch "$STATE/user"; echo claude-agent >"$STATE/groups"
EOS
cat >"$T/bin/usermod" <<'EOS'
#!/bin/bash
echo "usermod $*" >>"$CALLS"; echo "$(cat "$STATE/groups") $2" >"$STATE/groups"
EOS
# visudo -cqf <file>: fails when FAKE_VISUDO_FAIL is set
printf '#!/bin/bash\n[ -z "${FAKE_VISUDO_FAIL:-}" ]\n' >"$T/bin/visudo"
cat >"$T/bin/systemctl" <<'EOS'
#!/bin/bash
echo "systemctl $*" >>"$CALLS"
case "$1" in
  is-enabled|is-active) [ -e "$STATE/unit-${3:-$2}" ]; exit $? ;;
  enable) for a in "$@"; do case "$a" in claude-remote@*) touch "$STATE/unit-$a";; esac; done ;;
esac
exit 0
EOS
printf '#!/bin/bash\nexit 0\n' >"$T/bin/chown"
# the native installer: a script that puts a claude in ~/.local/bin
cat >"$T/bin/curl" <<'EOS'
#!/bin/bash
echo 'mkdir -p "$HOME/.local/bin"; printf "#!/bin/sh\necho 1.0\n" >"$HOME/.local/bin/claude"; chmod +x "$HOME/.local/bin/claude"'
EOS
chmod +x "$T/bin/"*
printf 'AGENT_RULES_HOST=fake\n' >"$T/env"
printf '# my rules\nMARKER-RULES-LINE\n' >"$T/my-rules.md"

# run <root> [args]: setup-vps against that root; CLAUDE_PROFILES and STATE come from the caller's variables
run() {
  local root=$1; shift
  : >"$T/calls.log"
  env -u CLAUDE_PROFILES HOME="$T/home" PATH="$T/bin:$PATH" STATE="$STATE" CALLS="$T/calls.log" SETUP_VPS_ROOT="$root" ROUTINES_ALLOW_UNMERGED=1 \
    AGENT_SETUP_ENV="$T/env" ${PROFS:+CLAUDE_PROFILES="$PROFS"} bash "$REPO/setup-vps" "$@" >"$T/out" 2>&1; echo $?
}
snap() { (cd "$1" && { find . -type l -exec sh -c 'echo "$1 -> $(readlink "$1")"' _ {} \; ; find . -type f -exec cksum {} + ; find . -type d; } | sort); }
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
ID=(--git-name "Agent Owner" --git-email "owner@example.invalid")
newroot() { R="$T/root-$1"; STATE="$T/state-$1"; mkdir -p "$R" "$STATE"; PROFS=""; }

# --- fresh run builds everything
newroot a
rc=$(run "$R" "${ID[@]}"); [ -z "${VERBOSE:-}" ] || cat "$T/out"
# commands as claude-agent start in /: the caller's cwd (an ssh home, 750 on Ubuntu 24.04) is not readable to that user
[ -s "$STATE/agent-cwd" ] && [ -z "$(grep -vx / "$STATE/agent-cwd")" ] && ok "commands as claude-agent run from /" || bad "claude-agent cwd: $(sort -u "$STATE/agent-cwd" 2>&1 | head -3)"
[ "$rc" = 0 ] && grep -q 'setup-vps: done' "$T/out" && ok "a fresh run exits 0" || bad "fresh rc=$rc: $(tail -8 "$T/out")"
grep -q 'useradd -m -s /bin/bash claude-agent' "$T/calls.log" && grep -q 'usermod -aG users claude-agent' "$T/calls.log" && grep -q 'usermod -aG systemd-journal claude-agent' "$T/calls.log" \
  && ok "user created and added to users and systemd-journal" || bad "user calls: $(cat "$T/calls.log")"
S="$R/etc/sudoers.d/claude-agent-ops"
cmp -s "$S" "$REPO/examples/claude-agent-ops.sudoers" && [ "$(mode "$S")" = 440 ] && ok "sudoers file written 0440, same bytes as the example" || bad "sudoers: $(ls -l "$S" 2>&1)"
cmp -s "$R/etc/systemd/system/claude.slice" "$REPO/routines/systemd/claude.slice" && grep -q 'systemctl daemon-reload' "$T/calls.log" && ok "claude.slice installed and systemd reloaded" || bad "slice"
grep -q '^MemoryHigh=75%' "$R/etc/systemd/system/claude.slice" && grep -q '^MemoryMax=85%' "$R/etc/systemd/system/claude.slice" && ok "slice caps are a percent of RAM" || bad "slice caps"
A="$R/opt/agent-rules"
[ -x "$A/hooks/token-guard.py" ] && [ -x "$A/hooks/guard-bash.sh" ] && [ -x "$A/hooks/session-brief" ] && [ -f "$A/hooks/verdict-stop.py" ] && [ -f "$A/hooks/wip-save.py" ] \
  && [ -f "$A/hooks/token_guard/__init__.py" ] && ok "hooks and token_guard/ in place" || bad "hooks: $(ls -R "$A/hooks" | head)"
[ "$(mode "$A/hooks/token-guard.py")" = 755 ] && [ "$(mode "$A")" = 755 ] && [ "$(mode "$A/CLAUDE.remote.md")" = 644 ] && ok "world-readable modes" || bad "modes"
[ -f "$A/skills/work-the-tracker/SKILL.md" ] && [ "$(readlink "$A/skills-remote/work-the-tracker")" = "../skills/work-the-tracker" ] \
  && [ "$(readlink "$A/skills-remote/onboard-repo")" = "../skills/onboard-repo" ] && ok "skills copied and linked in skills-remote" || bad "skills: $(ls -l "$A/skills-remote")"
cmp -s "$A/git-hooks/pre-commit" "$REPO/claude-remote-hooks/git-pre-commit" && [ -x "$A/git-hooks/pre-commit" ] && ok "git pre-commit installed" || bad "pre-commit"
grep -q 'five\|money' "$A/CLAUDE.remote.md" && grep -q 'On the server (claude-agent)' "$A/CLAUDE.remote.md" && ok "CLAUDE.remote.md from the example rules plus the server notes" || bad "rules"
H="$R/home/claude-agent"
[ "$(mode "$H/.claude")" = 700 ] && [ "$(readlink "$H/.claude/CLAUDE.md")" = /opt/agent-rules/CLAUDE.remote.md ] && [ "$(readlink "$H/.claude/skills")" = /opt/agent-rules/skills-remote ] \
  && ok "main profile: 700, CLAUDE.md and skills linked" || bad "profile: $(ls -la "$H/.claude")"
python3 - "$H/.claude/settings.json" <<'PY' && ok "settings.json registers the hooks (full token-guard, no --pr-only)" || bad "settings.json: $(cat "$H/.claude/settings.json")"
import json, sys
s = json.load(open(sys.argv[1])); M = "/opt/agent-rules/hooks/"
def cmds(ev): return [(g.get("matcher"), h["command"]) for g in s["hooks"].get(ev, []) for h in g["hooks"]]
pre = cmds("PreToolUse")
assert ("Bash|Read|Agent|Task|mcp__.*", M + "token-guard.py") in pre, pre
assert ("Bash", M + "guard-bash.sh") in pre, pre
assert not any("--pr-only" in c for _, c in pre + cmds("SessionStart"))
assert [c for _, c in cmds("Stop")] == [M + "verdict-stop.py", M + "wip-save.py"], cmds("Stop")
assert cmds("StopFailure")[0][1] == M + "wip-save.py" and cmds("SessionEnd")[0][1] == M + "wip-save.py"
n = cmds("Notification"); assert n[0][1] == "/usr/local/bin/claude-stuck" and "permission_prompt" in n[0][0] and "idle_prompt" not in n[0][0], n
assert s["permissions"]["defaultMode"] == "bypassPermissions" and s["permissions"]["disableAutoMode"] == "disable"
PY
[ -x "$H/.local/bin/claude" ] && ok "claude installed for claude-agent" || bad "claude missing"
[ -d "$H/work" ] && [ "$(mode "$H/work")" = 755 ] && ok "~/work made for the clones and the Remote Control servers" || bad "no ~/work: $(ls -ld "$H/work" 2>&1)"
(cd "$H" && HOME="$H" git config --global user.name) | grep -qx 'Agent Owner' && (cd "$H" && HOME="$H" git config --global core.hooksPath) | grep -qx /opt/agent-rules/git-hooks \
  && ok "git identity and core.hooksPath set" || bad "git config: $(cat "$H/.gitconfig" 2>&1)"
! grep -qiE 'password|secret|api[_-]?key' "$T/out" && ok "no secret-looking text in the output" || bad "output mentions a secret: $(grep -iE 'password|secret|api[_-]?key' "$T/out" | head -3)"
before=$(snap "$R")

# --- second run changes nothing
rc=$(run "$R" "${ID[@]}")
[ "$rc" = 0 ] && grep -q '(0 change(s))' "$T/out" && [ "$(snap "$R")" = "$before" ] && ! grep -q 'daemon-reload' "$T/calls.log" && ! grep -q 'useradd\|usermod' "$T/calls.log" \
  && ok "a second run changes nothing" || bad "second run rc=$rc: $(grep -v '^  .* is \|^==' "$T/out" | head -10)"
rc=$(run "$R" --dry-run "${ID[@]}")
[ "$rc" = 0 ] && grep -q 'nothing to change' "$T/out" && ok "--dry-run on a converged server exits 0" || bad "converged dry-run rc=$rc: $(tail -5 "$T/out")"

# --- dry run on a fresh root writes nothing, exits 1
newroot b
rc=$(run "$R" --dry-run "${ID[@]}")
[ "$rc" = 1 ] && grep -q 'would create user claude-agent' "$T/out" && grep -q 'would write /etc/systemd/system/claude.slice' "$T/out" && grep -q 'would write /etc/sudoers.d/claude-agent-ops' "$T/out" \
  && [ -z "$(find "$R" -mindepth 1 | head -1)" ] && [ ! -e "$STATE/user" ] && ! grep -q 'systemctl' "$T/calls.log" && ok "--dry-run on a fresh root: exit 1, lists the writes, creates nothing" \
  || bad "fresh dry-run rc=$rc files=$(find "$R" -mindepth 1 | head -3): $(tail -5 "$T/out")"

# --- an existing settings.json keeps its keys
newroot c
mkdir -p "$R/home/claude-agent/.claude"
cat >"$R/home/claude-agent/.claude/settings.json" <<'JSON'
{"model":"opus","permissions":{"defaultMode":"plan","allow":["Bash(ls)"]},"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"/x/mine.sh"}]}]}}
JSON
rc=$(run "$R" "${ID[@]}")
python3 - "$R/home/claude-agent/.claude/settings.json" <<'PY' && ok "existing settings.json keeps model, allow, defaultMode and its own hook, and gains ours" || bad "merge: $(cat "$R/home/claude-agent/.claude/settings.json")"
import json, sys
s = json.load(open(sys.argv[1]))
assert s["model"] == "opus" and s["permissions"]["allow"] == ["Bash(ls)"] and s["permissions"]["defaultMode"] == "plan"
cm = [h["command"] for g in s["hooks"]["PreToolUse"] for h in g["hooks"]]
assert "/x/mine.sh" in cm and "/opt/agent-rules/hooks/token-guard.py" in cm, cm
PY
ls "$R/home/claude-agent/.claude/" | grep -q '^settings.json.bak-' && ok "a settings.json.bak-<time> copy was written" || bad "no backup"
before=$(snap "$R"); rc=$(run "$R" "${ID[@]}")
[ "$rc" = 0 ] && [ "$(snap "$R")" = "$before" ] && ok "second run keeps the merged settings.json unchanged" || bad "settings rerun changed things"

# --- invalid JSON stops with nothing overwritten
newroot d; mkdir -p "$R/home/claude-agent/.claude"; echo '{bad' >"$R/home/claude-agent/.claude/settings.json"
rc=$(run "$R" "${ID[@]}")
[ "$rc" = 2 ] && grep -q 'not valid JSON' "$T/out" && [ "$(cat "$R/home/claude-agent/.claude/settings.json")" = '{bad' ] && ok "invalid settings.json stops the run and is left alone" || bad "bad json rc=$rc: $(tail -3 "$T/out")"

# --- two profiles; a hand-made file is backed up
newroot e; PROFS="main alt"
mkdir -p "$R/home/claude-agent/.claude-alt"; echo "hand" >"$R/home/claude-agent/.claude-alt/CLAUDE.md"
rc=$(run "$R" "${ID[@]}")
H="$R/home/claude-agent"
[ "$rc" = 0 ] && [ "$(mode "$H/.claude-alt")" = 700 ] && [ "$(readlink "$H/.claude-alt/settings.json")" = /home/claude-agent/.claude/settings.json ] \
  && [ "$(readlink "$H/.claude-alt/CLAUDE.md")" = /opt/agent-rules/CLAUDE.remote.md ] && [ "$(readlink "$H/.claude-alt/skills")" = /opt/agent-rules/skills-remote ] \
  && ok "alt profile: 700, settings.json linked to main's, CLAUDE.md and skills linked" || bad "alt rc=$rc: $(ls -la "$H/.claude-alt"; tail -4 "$T/out")"
[ "$(cat "$H"/.claude/backups/pre-setup-vps-*/.claude-alt_CLAUDE.md 2>/dev/null)" = hand ] && ok "the hand-made alt CLAUDE.md was backed up, not lost" || bad "no backup: $(find "$H/.claude/backups" 2>&1 | head)"
before=$(snap "$R"); rc=$(run "$R" "${ID[@]}")
[ "$rc" = 0 ] && [ "$(snap "$R")" = "$before" ] && ok "second run with two profiles changes nothing" || bad "two-profile rerun changed things"
PROFS=""

# --- --rules, and a bad sudoers file installs nothing
newroot f
rc=$(run "$R" --rules "$T/my-rules.md" "${ID[@]}")
grep -q MARKER-RULES-LINE "$R/opt/agent-rules/CLAUDE.remote.md" && ok "--rules file becomes CLAUDE.remote.md" || bad "rules file not used"
newroot g
rc=$(FAKE_VISUDO_FAIL=1 run "$R" "${ID[@]}")
[ "$rc" = 2 ] && [ ! -e "$R/etc/sudoers.d/claude-agent-ops" ] && grep -q 'visudo refused' "$T/out" && ok "a sudoers file visudo refuses is not installed" || bad "visudo rc=$rc: $(tail -3 "$T/out")"

# --- --remote needs the unit from setup-claude-routines, then enables once
newroot h
rc=$(run "$R" --remote main:work "${ID[@]}")
[ "$rc" = 2 ] && grep -q 'run setup-claude-routines first' "$T/out" && ok "--remote without the unit stops and names setup-claude-routines" || bad "remote w/o unit rc=$rc: $(tail -3 "$T/out")"
newroot i; mkdir -p "$R/etc/systemd/system"; cp "$REPO/routines/systemd/claude-remote@.service" "$R/etc/systemd/system/"
rc=$(run "$R" --remote main:work --remote main:other "${ID[@]}")
grep -q 'systemctl enable --now claude-remote@main:work.service' "$T/calls.log" && grep -q 'enable --now claude-remote@main:other.service' "$T/calls.log" && [ "$rc" = 0 ] \
  && ok "--remote (repeated) enables and starts each server" || bad "remote rc=$rc: $(cat "$T/calls.log")"
rc=$(run "$R" --remote main:work --remote main:other "${ID[@]}")
! grep -q 'enable --now' "$T/calls.log" && grep -q 'claude-remote@main:work.service is running' "$T/out" && ok "a running server is left alone" || bad "remote rerun: $(cat "$T/calls.log")"

# --- input checks
newroot j
rc=$(run "$R" --remote nonsense); [ "$rc" = 64 ] && ok "--remote without profile:target is refused" || bad "remote arg rc=$rc"
PROFS="Bad_Name"; rc=$(run "$R"); [ "$rc" = 64 ] && grep -q "bad profile name" "$T/out" && ok "a bad CLAUDE_PROFILES name is refused" || bad "profile name rc=$rc"
PROFS=""
# the example routine is what a new owner copies (docs/GETTING-STARTED.md step 3): the installer must accept it
erc=0; env -u CLAUDE_PROFILES HOME="$T/home" PATH="$T/bin:$PATH" AGENT_SETUP_ENV="$T/env" ROUTINES_ALLOW_UNMERGED=1 ROUTINE_CONF_DIR="$REPO/examples/claude-routines" \
  bash "$REPO/setup-claude-routines" --dry-run >"$T/out" 2>&1 || erc=$?
[ "$erc" = 0 ] && grep -q '^  nightly$' "$T/out" && ok "setup-claude-routines --dry-run accepts examples/claude-routines" || bad "example routine refused (rc=$erc): $(tail -2 "$T/out")"
bash -n "$REPO/setup-vps" && ok "bash -n setup-vps" || bad "syntax"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
