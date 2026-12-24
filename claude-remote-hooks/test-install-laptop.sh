#!/bin/bash
# install-laptop on a temp HOME: a fresh install works (the installed guard blocks a push to main), a second run changes
# nothing, an existing settings.json keeps its keys and hooks and gets a backup, --check reports without writing, bad JSON
# stops it. No network. Usage: bash claude-remote-hooks/test-install-laptop.sh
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
[ -x "$H/.claude/hooks/guard-bash.sh" ] && [ -d "$H/.claude/skills/work-the-tracker" ] && [ -L "$H/.local/bin/tracker" ] && [ -L "$H/.local/bin/task-doc" ] && [ -f "$H/.config/claude-agent-setup/env" ] \
  && ok "hooks, skills, tools and env file in place" || bad "files missing: $(ls -R "$H" | head -20)"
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

# Build a clean PATH without agy so we can test both absent and present agy cleanly
NO_AGY_BIN="$T/no-agy-bin"; mkdir -p "$NO_AGY_BIN"
python3 - "$NO_AGY_BIN" <<'PY'
import os, shutil, sys
d = sys.argv[1]
for tool in ("git", "python3", "jq", "gh", "bash", "env", "mkdir", "cp", "mv", "rm", "ln", "cmp", "diff", "chmod", "readlink", "sed", "cat", "grep", "ls", "dirname", "basename", "tr"):
    p = shutil.which(tool)
    if p:
        dst = os.path.join(d, tool)
        if not os.path.exists(dst):
            os.symlink(p, dst)
PY
inst_path() { # inst_path <path> <home> [args]
  local p=$1 h=$2; shift 2
  env -u CLAUDE_CONFIG_DIR -u AGENT_SETUP_ENV -u INSTALL_BIN_DIR -u GEMINI_CONFIG_DIR PATH="$p" HOME="$h" bash "$REPO/install-laptop" "$@" >"$T/out" 2>&1; echo $?
}

# Neither agy nor ~/.gemini exists: agy-guard and ~/.gemini are untouched
H="$T/noagy"; mkdir -p "$H"
[ "$(inst_path "$NO_AGY_BIN" "$H")" = 0 ] && [ ! -e "$H/.claude/hooks/agy-guard" ] && [ ! -e "$H/.gemini" ] \
  && ok "without agy or ~/.gemini: agy-guard and ~/.gemini not created" || bad "noagy: $(cat "$T/out")"

# ~/.gemini exists (without agy on PATH): installs agy-guard, agy-guard.json, hooks.json, settings.json; idempotent
H="$T/gemini"; mkdir -p "$H/.gemini"
[ "$(inst_path "$NO_AGY_BIN" "$H" --check)" = 1 ] && [ ! -e "$H/.gemini/config/hooks.json" ] && [ ! -e "$H/.gemini/antigravity-cli/settings.json" ] \
  && ok "agy --check on ~/.gemini: exit 1, writes nothing" || bad "agy --check: $(cat "$T/out")"
[ "$(inst_path "$NO_AGY_BIN" "$H")" = 0 ] && [ -x "$H/.claude/hooks/agy-guard" ] && [ -f "$H/.claude/hooks/agy-guard.json" ] \
  && [ -f "$H/.gemini/config/hooks.json" ] && [ -f "$H/.gemini/antigravity-cli/settings.json" ] \
  && ok "agy install with ~/.gemini: installs agy-guard, hooks.json, settings.json" || bad "agy install: $(cat "$T/out")"
python3 - "$H" <<'PY' && ok "agy fresh hooks.json and settings.json have expected structure and installed hook blocks secrets" || bad "agy verify failed"
import json, os, subprocess, sys
H = sys.argv[1]
hk = json.load(open(os.path.join(H, ".gemini/config/hooks.json")))
groups = hk["agy-guard"]["PreToolUse"]
assert any("matcher" not in g for g in groups), "the guard must run for every tool"
cmd = next(h["command"] for g in groups if "matcher" not in g for h in g["hooks"])
st = json.load(open(os.path.join(H, ".gemini/antigravity-cli/settings.json")))
deny = st["permissions"]["deny"]
assert any(".env" in x for x in deny) and any(".ssh" in x for x in deny), deny
r = subprocess.run([cmd], input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "cat .env", "Cwd": H}}}), text=True, capture_output=True, env=dict(os.environ, HOME=H))
assert r.returncode == 0 and json.loads(r.stdout)["decision"] == "deny", (r.returncode, r.stdout, r.stderr)
r2 = subprocess.run([cmd], input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status", "Cwd": H}}}), text=True, capture_output=True, env=dict(os.environ, HOME=H))
assert r2.returncode == 0 and json.loads(r2.stdout)["decision"] == "allow", (r2.returncode, r2.stdout, r2.stderr)
PY
cp "$H/.gemini/config/hooks.json" "$T/agy_hooks_before.json"
cp "$H/.gemini/antigravity-cli/settings.json" "$T/agy_settings_before.json"
[ "$(inst_path "$NO_AGY_BIN" "$H")" = 0 ] && cmp -s "$T/agy_hooks_before.json" "$H/.gemini/config/hooks.json" \
  && cmp -s "$T/agy_settings_before.json" "$H/.gemini/antigravity-cli/settings.json" && grep -q 'done (0 change' "$T/out" \
  && ok "agy second run changes nothing" || bad "agy second run: $(cat "$T/out")"
[ "$(inst_path "$NO_AGY_BIN" "$H" --check)" = 0 ] && grep -q 'up to date' "$T/out" \
  && ok "agy --check after install: exit 0" || bad "agy --check after: $(cat "$T/out")"

# Fake agy binary on PATH (no ~/.gemini yet) triggers install too
FAKE_AGY_BIN="$T/fake-agy-bin"; mkdir -p "$FAKE_AGY_BIN"
printf '#!/bin/sh\nexit 0\n' >"$FAKE_AGY_BIN/agy"; chmod 755 "$FAKE_AGY_BIN/agy"
H="$T/withagy"; mkdir -p "$H"
[ "$(inst_path "$FAKE_AGY_BIN:$NO_AGY_BIN" "$H")" = 0 ] && [ -x "$H/.claude/hooks/agy-guard" ] \
  && [ -f "$H/.gemini/config/hooks.json" ] && [ -f "$H/.gemini/antigravity-cli/settings.json" ] \
  && ok "agy on PATH without ~/.gemini still installs agy-guard and config" || bad "withagy: $(cat "$T/out")"

# Existing hooks.json and antigravity-cli/settings.json: merged, backups written, trustedWorkspaces home -> ~/Projects
H="$T/agyexist"; mkdir -p "$H/.gemini/config" "$H/.gemini/antigravity-cli"
cat >"$H/.gemini/config/hooks.json" <<'JSON'
{"custom-hook": {"PreToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "/opt/mine/hook.sh"}]}]}}
JSON
cat >"$H/.gemini/antigravity-cli/settings.json" <<JSON
{"theme": "dark", "permissions": {"deny": ["Bash(custom:*)"]}, "trustedWorkspaces": ["$H", "$H/Other"]}
JSON
[ "$(inst_path "$NO_AGY_BIN" "$H")" = 0 ] || bad "agyexist install: $(cat "$T/out")"
python3 - "$H" <<'PY' && ok "existing agy files merged, trustedWorkspaces home replaced by ~/Projects" || bad "agyexist merge failed"
import json, os, sys
H = sys.argv[1]
hk = json.load(open(os.path.join(H, ".gemini/config/hooks.json")))
assert "custom-hook" in hk and "agy-guard" in hk, hk
st = json.load(open(os.path.join(H, ".gemini/antigravity-cli/settings.json")))
assert st["theme"] == "dark"
assert st["permissions"]["deny"][0] == "Bash(custom:*)" and len(st["permissions"]["deny"]) > 5, st["permissions"]["deny"]
tw = st["trustedWorkspaces"]
assert H not in tw and os.path.join(H, "Projects") in tw and os.path.join(H, "Other") in tw, tw
PY
ls "$H/.gemini/config/"hooks.json.bak-* >/dev/null 2>&1 && ls "$H/.gemini/antigravity-cli/"settings.json.bak-* >/dev/null 2>&1 \
  && ok "dated backups written for both existing agy files" || bad "missing agy backups"
[ "$(inst_path "$NO_AGY_BIN" "$H")" = 0 ] && grep -q 'done (0 change' "$T/out" \
  && ok "second run after agy merge changes nothing" || bad "agyexist second run: $(cat "$T/out")"

# Invalid JSON in hooks.json: stops with message, leaves both agy files untouched
H="$T/agybadhooks"; mkdir -p "$H/.gemini/config" "$H/.gemini/antigravity-cli"
printf '{broken' >"$H/.gemini/config/hooks.json"
printf '{"theme":"dark"}\n' >"$H/.gemini/antigravity-cli/settings.json"
rc=$(inst_path "$NO_AGY_BIN" "$H")
[ "$rc" = 1 ] && grep -q 'not valid JSON' "$T/out" \
  && [ "$(cat "$H/.gemini/config/hooks.json")" = '{broken' ] \
  && [ "$(cat "$H/.gemini/antigravity-cli/settings.json")" = '{"theme":"dark"}' ] \
  && ok "invalid agy hooks.json: stops, says why, changes neither file" || bad "agybadhooks rc=$rc: $(cat "$T/out")"

# Invalid JSON in antigravity-cli/settings.json: stops with message, leaves both agy files untouched
H="$T/agybadsettings"; mkdir -p "$H/.gemini/config" "$H/.gemini/antigravity-cli"
printf '{"keep": {}}\n' >"$H/.gemini/config/hooks.json"
printf '{broken' >"$H/.gemini/antigravity-cli/settings.json"
rc=$(inst_path "$NO_AGY_BIN" "$H")
[ "$rc" = 1 ] && grep -q 'not valid JSON' "$T/out" \
  && [ "$(cat "$H/.gemini/config/hooks.json")" = '{"keep": {}}' ] \
  && [ "$(cat "$H/.gemini/antigravity-cli/settings.json")" = '{broken' ] \
  && ok "invalid agy settings.json: stops, says why, changes neither file" || bad "agybadsettings rc=$rc: $(cat "$T/out")"

# Global pre-commit (T-136): a fresh HOME gets core.hooksPath set and the hook installed; a hooksPath you set is kept;
# --check writes nothing; a second run changes nothing.
H="$T/pc"; mkdir -p "$H"
[ "$(inst "$H" --check)" = 1 ] && [ -z "$(HOME="$H" git config --global --get core.hooksPath)" ] && [ ! -e "$H/.config/git/hooks" ] \
  && ok "--check: reports the pre-commit, sets and writes nothing" || bad "pc check: $(cat "$T/out")"
[ "$(inst "$H")" = 0 ] && [ "$(HOME="$H" git config --global --get core.hooksPath)" = "$H/.config/git/hooks" ] \
  && cmp -s "$REPO/claude-remote-hooks/git-pre-commit" "$H/.config/git/hooks/pre-commit" && [ -x "$H/.config/git/hooks/pre-commit" ] \
  && ok "fresh HOME: hooksPath set, pre-commit installed" || bad "pc install: $(cat "$T/out")"
[ "$(inst "$H")" = 0 ] && grep -q 'done (0 change' "$T/out" && ok "pre-commit: second run changes nothing" || bad "pc rerun: $(cat "$T/out")"
H="$T/pcown"; mkdir -p "$H/own"; HOME="$H" git config --global core.hooksPath "$H/own"
[ "$(inst "$H")" = 0 ] && [ "$(HOME="$H" git config --global --get core.hooksPath)" = "$H/own" ] && [ -x "$H/own/pre-commit" ] && [ ! -e "$H/.config/git/hooks" ] \
  && ok "an existing hooksPath is kept and gets the pre-commit" || bad "pc own: $(cat "$T/out")"

# the shims keep a repo's own hooks working under the new global hooksPath; the pre-commit refuses a fake key (stub gitleaks)
H="$T/pc"; R="$T/pcrepo"; git init -q "$R"; mkdir -p "$R/.git/hooks"
printf '#!/bin/sh\necho ran >"%s/pushed"\n' "$T" >"$R/.git/hooks/pre-push"; chmod +x "$R/.git/hooks/pre-push"
(cd "$R" && HOME="$H" "$H/.config/git/hooks/pre-push" origin url </dev/null) && [ -f "$T/pushed" ] \
  && ok "forwarding shim runs the repo's own pre-push" || bad "pc shim"
printf '#!/bin/sh\ngit diff --cached | grep -q AKIA && exit 1\nexit 0\n' >"$T/stubgl"; chmod +x "$T/stubgl"
G="env HOME=$H GIT_CONFIG_NOSYSTEM=1 GITLEAKS_BIN=$T/stubgl git -C $R -c user.name=t -c user.email=t@t"
echo "k=AKIAABCDEFGHIJKLMNOP" >"$R/f"; git -C "$R" add f
$G commit -qm x >/dev/null 2>&1 && bad "installed hook let a fake key commit" || ok "installed hook refuses a fake-key commit"
echo hello >"$R/f"; git -C "$R" add f; $G commit -qm y >/dev/null 2>&1 && ok "a clean commit passes" || bad "clean commit refused"
if command -v gitleaks >/dev/null 2>&1; then
  printf 'aws_access_key_id = AKIAIOSFODNN7EXAMPLF\naws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY\n' >"$R/g"; git -C "$R" add g
  env HOME="$H" git -C "$R" -c user.name=t -c user.email=t@t commit -qm z >/dev/null 2>&1 && bad "real gitleaks let a fake AWS key commit" || ok "real gitleaks refuses a fake AWS key commit"
else echo "skip real gitleaks fake-key commit (not installed)"; fi
# a different pre-commit already in your hooksPath is backed up; no shims go into a hooksPath you own
H="$T/pcown"; printf '#!/bin/sh\necho mine\n' >"$H/own/pre-commit"; chmod +x "$H/own/pre-commit"
[ "$(inst "$H")" = 0 ] && ls "$H/own"/pre-commit.bak-* >/dev/null 2>&1 && grep -q mine "$H/own"/pre-commit.bak-* \
  && [ ! -e "$H/own/pre-push" ] && ok "own pre-commit backed up; no shims in your hooksPath" || bad "pc backup: $(ls "$H/own")"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
