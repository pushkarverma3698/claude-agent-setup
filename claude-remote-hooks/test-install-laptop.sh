#!/bin/bash
# install-laptop on a temp HOME: a fresh install works (the installed guard blocks a push to main), a second run changes
# nothing, an existing settings.json keeps its keys and hooks and gets a backup, --check reports without writing, bad JSON
# stops it, and every folder under skills/ is installed. No network. Usage: bash claude-remote-hooks/test-install-laptop.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$HERE/.."
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
inst() { # inst <home> [args]: run the installer with HOME=<home>
  local h=$1; shift
  env -u CLAUDE_CONFIG_DIR -u AGENT_SETUP_ENV -u INSTALL_BIN_DIR HOME="$h" bash "$REPO/install-laptop" "$@" >"$T/out" 2>&1; echo $?
}
count() { python3 -c "import json,sys; s=json.load(open(sys.argv[1])); print(sum(sys.argv[2] in h.get('command','') for gs in s['hooks'].values() for g in gs for h in g['hooks']))" "$@"; }

H="$T/fresh"; mkdir -p "$H"
[ "$(inst "$H" --check)" = 1 ] && [ ! -e "$H/.claude" ] && ok "--check on a fresh HOME: exit 1, writes nothing" || bad "--check fresh: $(cat "$T/out")"
[ "$(inst "$H")" = 0 ] && ok "fresh install exits 0" || bad "fresh install: $(cat "$T/out")"
for f in token-guard.py guard-bash.sh verdict-stop.py wip-save.py token_guard/__init__.py; do
  [ -e "$H/.claude/hooks/$f" ] || bad "missing hook $f"
done
[ -x "$H/.claude/hooks/guard-bash.sh" ] && [ -d "$H/.claude/skills/work-the-tracker" ] && [ -L "$H/.local/bin/tracker" ] && [ -f "$H/.config/claude-agent-setup/env" ] \
  && ok "hooks, skills, tools and env file in place" || bad "files missing: $(ls -R "$H" | head -20)"
missing=""
for sd in "$REPO"/skills/*/; do n=$(basename "$sd"); diff -rq "$sd" "$H/.claude/skills/$n" >/dev/null 2>&1 || missing="$missing $n"; done
[ -z "$missing" ] && [ "$(ls "$REPO"/skills | wc -l)" -ge 9 ] && [ -f "$H/.claude/skills/pr-adversary/reference.md" ] \
  && ok "every skill under skills/ is installed whole (not a fixed list)" || bad "skills not installed:$missing"
[ "$(count "$H/.claude/settings.json" token-guard.py)" = 2 ] && [ "$(count "$H/.claude/settings.json" wip-save.py)" = 3 ] \
  && [ "$(count "$H/.claude/settings.json" session-brief)" = 1 ] && ok "settings.json registers every hook" || bad "settings: $(cat "$H/.claude/settings.json")"
o=$(echo '{"tool_name":"Bash","tool_input":{"command":"git push origin main"}}' | HOME="$H" "$H/.claude/hooks/guard-bash.sh" 2>&1); rc=$?
[ "$rc" = 2 ] && ok "the installed guard blocks a push to main" || bad "guard-bash rc=$rc: $o"
o=$(echo '{"tool_name":"Bash","tool_input":{"command":"ls"}}' | HOME="$H" "$H/.claude/hooks/token-guard.py" --pr-only 2>&1); rc=$?
[ "$rc" = 0 ] && ok "the installed token-guard (with token_guard/) allows ls" || bad "token-guard rc=$rc: $o"

cp "$H/.claude/settings.json" "$T/before.json"
[ "$(inst "$H")" = 0 ] && cmp -s "$T/before.json" "$H/.claude/settings.json" && grep -q 'done (0 change' "$T/out" \
  && ok "second run changes nothing" || bad "second run: $(cat "$T/out")"
[ "$(inst "$H" --check)" = 0 ] && grep -q 'up to date' "$T/out" && ok "--check after install: exit 0" || bad "--check after: $(cat "$T/out")"

H="$T/existing"; mkdir -p "$H/.claude"
cat >"$H/.claude/settings.json" <<'JSON'
{"model": "sonnet", "permissions": {"allow": ["Bash(ls:*)"]},
 "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/mine/check.sh"}]}],
           "Stop": [{"hooks": [{"type": "command", "command": "$HOME/.claude/hooks/verdict-stop.py", "timeout": 10}]}]}}
JSON
[ "$(inst "$H")" = 0 ] || bad "existing install: $(cat "$T/out")"
python3 - "$H/.claude/settings.json" <<'PY' && ok "existing settings keep their keys and hooks; ours are added once" || bad "merge: $(cat "$H/.claude/settings.json")"
import json, sys
s = json.load(open(sys.argv[1]))
assert s["model"] == "sonnet" and s["permissions"]["allow"] == ["Bash(ls:*)"]
bash = [h["command"] for g in s["hooks"]["PreToolUse"] if g.get("matcher") == "Bash" for h in g["hooks"]]
assert bash[0] == "/opt/mine/check.sh" and any("guard-bash.sh" in c for c in bash), bash
stop = [h["command"] for g in s["hooks"]["Stop"] for h in g["hooks"]]
assert sum("verdict-stop.py" in c for c in stop) == 1 and any("wip-save.py" in c for c in stop), stop
PY
ls "$H/.claude/"settings.json.bak-* >/dev/null 2>&1 && ok "a backup is written before the change" || bad "no backup"

H="$T/badjson"; mkdir -p "$H/.claude"; echo '{"hooks": ' >"$H/.claude/settings.json"
rc=$(inst "$H"); [ "$rc" = 1 ] && grep -q 'not valid JSON' "$T/out" && [ "$(cat "$H/.claude/settings.json")" = '{"hooks": ' ] \
  && ok "broken settings.json: stops, says why, leaves the file" || bad "bad json rc=$rc: $(cat "$T/out")"

H="$T/linked"; mkdir -p "$H/.claude/skills" "$T/mine"; ln -s "$T/mine" "$H/.claude/skills/work-the-tracker"
[ "$(inst "$H")" = 0 ] && [ "$(readlink "$H/.claude/skills/work-the-tracker")" = "$T/mine" ] && grep -q 'is a link' "$T/out" \
  && ok "a skill that is a link is left alone" || bad "linked skill: $(cat "$T/out")"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
