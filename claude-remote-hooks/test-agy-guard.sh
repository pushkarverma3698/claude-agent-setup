#!/bin/bash
# Tests for agy-guard: golden replay of test-guard-bash.sh and test-token-guard-golden.sh (--pr-only),
# fail-closed cases, secret/prod-path rules, extra shell rules (rm -r outside Cwd, push main/master,
# force push), ordinary allowed operations, and Claude PreToolUse sync check with install-laptop.
# No network, no tokens. Usage: bash claude-remote-hooks/test-agy-guard.sh
# the names and arguments agy 1.6.1 really sends (live run 2026-12-20), and a tool nobody has heard of
for c in '{"name":"read_file","args":{"Path":"/w/.env"}}' '{"name":"edit_file","args":{"Path":"/w/.env","Target":"a","Replacement":"b"}}' '{"name":"brand_new_tool","args":{"SourcePath":"/w/a","TargetPath":"/w/.env"}}'; do
  out=$(printf '{"cwd":"/w","toolCall":%s}' "$c" | python3 "$(dirname "$0")/agy-guard")
  case "$out" in *'"deny"'*) echo "ok   live tool names: $c refused";; *) echo "FAIL live tool names: $c -> $out"; exit 1;; esac
done
out=$(printf '{"cwd":"/w","toolCall":{"name":"read_file","args":{"Path":"/w/a.txt"}}}' | python3 "$(dirname "$0")/agy-guard")
case "$out" in *'"allow"'*) echo "ok   an ordinary read is allowed";; *) echo "FAIL ordinary read: $out"; exit 1;; esac
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
GUARD="$HERE/agy-guard"
T=$(mktemp -d)
cleanup() { python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" "$T"; }
trap cleanup EXIT

fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails + 1)); }

if [ ! -x "$GUARD" ]; then
  bad "agy-guard missing or not executable at $GUARD"
  echo "$fails failed"
  exit 1
fi

WS="$T/worktree"
FAKE_HOME="$T/home"
mkdir -p "$WS/sub" "$FAKE_HOME/.ssh" "$FAKE_HOME/.config/gh" "$FAKE_HOME/.gemini/antigravity-cli" "$T/outside"
printf 'hello\n' >"$WS/README.md"
printf 'FOO=example\n' >"$WS/.env.example"
printf 'SECRET=1\n' >"$WS/.env"
printf 'PRIVATE\n' >"$FAKE_HOME/.ssh/id_rsa"
printf 'gh_tok\n' >"$FAKE_HOME/.config/gh/hosts.yml"
printf '{"tok":"x"}\n' >"$FAKE_HOME/.gemini/oauth_creds.json"

python3 - "$HERE" "$REPO" "$GUARD" "$T" "$WS" "$FAKE_HOME" <<'PY'
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys

HERE, REPO, GUARD, T, WS, FAKE_HOME = sys.argv[1:7]
fails = 0


def ok(msg):
    print(f"ok   {msg}")


def bad(msg):
    global fails
    print(f"FAIL {msg}")
    fails += 1


def call_guard(payload, guard_path=GUARD, env_extra=None):
    env = os.environ.copy()
    env["HOME"] = FAKE_HOME
    if env_extra:
        env.update(env_extra)
    raw_in = payload if isinstance(payload, str) else json.dumps(payload)
    r = subprocess.run([guard_path], input=raw_in, text=True, capture_output=True, env=env)
    return r.returncode, r.stdout, r.stderr


def expect(want, payload, label, guard_path=GUARD, env_extra=None, reason_sub=None):
    rc, out, err = call_guard(payload, guard_path=guard_path, env_extra=env_extra)
    if rc != 0:
        bad(f"{label}: expected exit 0, got {rc} (stdout={out!r} stderr={err!r})")
        return
    try:
        data = json.loads(out)
    except Exception as e:
        bad(f"{label}: stdout not valid JSON ({e}): {out!r}")
        return
    dec = data.get("decision")
    if dec != want:
        bad(f"{label}: want decision={want!r}, got {data!r}")
        return
    if want == "deny":
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            bad(f"{label}: deny missing non-empty reason: {data!r}")
            return
        if len(reason) > 600:
            bad(f"{label}: deny reason exceeds 600 chars ({len(reason)})")
            return
        if reason_sub and reason_sub.lower() not in reason.lower():
            bad(f"{label}: reason {reason!r} missing {reason_sub!r}")
            return
    ok(label)


def run_cmd_payload(cmd, cwd=WS):
    return {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd, "Cwd": cwd}}}


# 0. The sandbox escape: agy retries a refused command with BypassSandbox=true
for v, want in ((True, "deny"), ("true", "deny"), (1, "deny"), (False, "allow"), (None, "allow")):
    p = run_cmd_payload("python3 --version")
    p["toolCall"]["args"]["BypassSandbox"] = v
    expect(want, p, f"BypassSandbox={v!r} -> {want}", reason_sub="sandbox" if want == "deny" else None)

# ---------------------------------------------------------------------------
# 1. Replay test-guard-bash.sh cases through agy-guard
# ---------------------------------------------------------------------------
gb_cases = []
with open(os.path.join(HERE, "test-guard-bash.sh"), encoding="utf-8") as fh:
    for line in fh:
        m = re.match(r"^check\s+([02])\s+'(.*)'\s*$", line.strip())
        if m:
            gb_cases.append((int(m.group(1)), m.group(2)))

if len(gb_cases) < 10:
    bad(f"parsed too few guard-bash cases ({len(gb_cases)})")
else:
    gb_ok = 0
    for want_rc, cmd in gb_cases:
        want = "deny" if want_rc == 2 else "allow"
        rc, out, err = call_guard(run_cmd_payload(cmd))
        try:
            data = json.loads(out)
        except Exception:
            data = {}
        if rc == 0 and data.get("decision") == want and (want == "allow" or (data.get("reason") and len(data["reason"]) <= 600)):
            gb_ok += 1
        else:
            bad(f"guard-bash replay ({want}): {cmd!r} -> rc={rc} out={out!r}")
    if gb_ok == len(gb_cases):
        ok(f"guard-bash replay: all {gb_ok} cases match")

# ---------------------------------------------------------------------------
# 2. Replay test-token-guard-golden.sh (--pr-only cases) through agy-guard
# ---------------------------------------------------------------------------
run_dir = os.path.join(T, "golden_run")
os.makedirs(run_dir, exist_ok=True)
shutil.copy(os.path.join(HERE, "test-token-guard.sh"), os.path.join(run_dir, "test-token-guard.sh"))
replay_log = os.path.join(T, "golden_replay.jsonl")

shim_code = f'''#!/usr/bin/env python3
import json, os, subprocess, sys

REAL_HOOK = {os.path.join(HERE, "token-guard.py")!r}
AGY_GUARD = {GUARD!r}
LOG_FILE = {replay_log!r}

raw = sys.stdin.buffer.read()
r = subprocess.run([sys.executable, REAL_HOOK, *sys.argv[1:]], input=raw, capture_output=True)

if "--pr-only" in sys.argv[1:]:
    try:
        ev = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        ev = None
    if isinstance(ev, dict) and ev.get("hook_event_name") == "PreToolUse":
        tn = ev.get("tool_name")
        ti = ev.get("tool_input") or {{}}
        cwd = ev.get("cwd") or os.getcwd()
        agy_in = None
        if tn == "Bash":
            agy_in = {{"toolCall": {{"name": "run_command", "args": {{"CommandLine": ti.get("command", ""), "Cwd": cwd}}}}}}
        elif tn == "Read":
            agy_in = {{"toolCall": {{"name": "view_file", "args": {{"AbsolutePath": ti.get("file_path", "")}}}}}}
        elif tn == "Write":
            agy_in = {{"toolCall": {{"name": "write_to_file", "args": {{"TargetFile": ti.get("file_path", "")}}}}}}
        elif tn == "Edit":
            agy_in = {{"toolCall": {{"name": "replace_file_content", "args": {{"TargetFile": ti.get("file_path", "")}}}}}}
        elif tn == "Grep":
            agy_in = {{"toolCall": {{"name": "grep_search", "args": {{"SearchPath": ti.get("path", "")}}}}}}
        elif tn not in ("Agent", "Task"):
            agy_in = {{"toolCall": {{"name": tn, "args": ti}}}}
        if agy_in is not None:
            agy_env = os.environ.copy()
            if "FAKE_TRACKER_LOG" in agy_env:
                agy_env["FAKE_TRACKER_LOG"] = os.devnull
            ar = subprocess.run([AGY_GUARD], input=json.dumps(agy_in), text=True, capture_output=True, env=agy_env)
            rec = {{
                "tool": tn,
                "cmd": ti.get("command", ""),
                "tg_rc": r.returncode,
                "agy_rc": ar.returncode,
                "agy_out": ar.stdout,
                "agy_err": ar.stderr,
            }}
            with open(LOG_FILE, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(rec) + "\\n")

sys.stdout.buffer.write(r.stdout)
sys.stderr.buffer.write(r.stderr)
sys.exit(r.returncode)
'''
shim_path = os.path.join(run_dir, "token-guard.py")
with open(shim_path, "w", encoding="utf-8") as fh:
    fh.write(shim_code)
os.chmod(shim_path, 0o755)

tg_env = dict(os.environ, LC_ALL="C")
sr = subprocess.run(["bash", os.path.join(run_dir, "test-token-guard.sh")], capture_output=True, text=True, env=tg_env)
if sr.returncode != 0:
    bad(f"test-token-guard.sh under shim failed (rc={sr.returncode}): {sr.stdout[-400:]}{sr.stderr[-400:]}")
else:
    # Also replay the two direct --pr-only PreToolUse calls from test-token-guard-golden.sh
    direct_dir = os.path.join(T, "direct")
    os.makedirs(direct_dir, exist_ok=True)
    with open(os.path.join(direct_dir, "big.txt"), "w", encoding="utf-8") as fh:
        fh.writelines(f"{i}\n" for i in range(1, 1001))
    direct_pol = os.path.join(direct_dir, "none.json")
    with open(direct_pol, "w", encoding="utf-8") as fh:
        json.dump({"repos": {"acme/task-api": {"bases": ["chore/integration"], "task": "T-NNN", "format": "task-contract.md step 7"}}}, fh)
    denv = dict(os.environ, TOKEN_GUARD_DEFAULTS=direct_pol, TOKEN_GUARD_POLICY=direct_pol)
    for payload in (
        {"hook_event_name": "PreToolUse", "tool_name": "Read", "cwd": direct_dir, "tool_input": {"file_path": os.path.join(direct_dir, "big.txt")}},
        {"hook_event_name": "PreToolUse", "tool_name": "mcp__x__send", "tool_input": {"t": "a" * 6000}},
    ):
        subprocess.run([sys.executable, shim_path, "--pr-only"], input=json.dumps(payload), text=True, capture_output=True, env=denv)

    records = [json.loads(ln) for ln in open(replay_log, encoding="utf-8") if ln.strip()]
    mismatches = []
    force_lease_checked = False
    for rec in records:
        try:
            data = json.loads(rec["agy_out"])
        except Exception:
            mismatches.append(f"bad json: {rec}")
            continue
        if rec["agy_rc"] != 0:
            mismatches.append(f"non-zero rc: {rec}")
            continue
        want = "deny" if rec["tg_rc"] == 2 else "allow"
        got = data.get("decision")
        if "--force-with-lease" in rec["cmd"] and want == "allow":
            # Build #3 explicitly refuses ANY force push (stricter than token-guard --pr-only)
            force_lease_checked = True
            if got != "deny":
                mismatches.append(f"expected agy-guard to deny --force-with-lease: {rec}")
            continue
        if got != want:
            mismatches.append(f"want {want} got {got} for {rec['tool']} {rec['cmd']!r} -> {data}")
        if got == "deny" and (not data.get("reason") or len(data["reason"]) > 600):
            mismatches.append(f"bad deny reason for {rec['cmd']!r}: {data}")

    if len(records) < 95:
        bad(f"golden replay ran too few --pr-only cases ({len(records)})")
    elif not force_lease_checked:
        bad("golden replay did not encounter --force-with-lease case")
    elif mismatches:
        bad(f"golden replay had {len(mismatches)} mismatch(es): {mismatches[:5]}")
    else:
        ok(f"token-guard golden --pr-only replay: {len(records)} cases verified (including stricter force-with-lease deny)")

# ---------------------------------------------------------------------------
# 3. Fail-closed cases + unknown tool allow
# ---------------------------------------------------------------------------
expect("deny", "", "fail-closed: empty stdin")
expect("deny", "{not valid json", "fail-closed: unreadable JSON")
expect("deny", "[]", "fail-closed: non-object JSON")
expect("deny", {}, "fail-closed: missing toolCall")
expect("deny", {"toolCall": "bad"}, "fail-closed: non-object toolCall")
expect("deny", {"toolCall": {"name": 123, "args": {}}}, "fail-closed: non-string tool name")
expect("deny", {"toolCall": {"name": "run_command", "args": "bad"}}, "fail-closed: run_command non-object args")
expect("deny", {"toolCall": {"name": "run_command", "args": {"Cwd": WS}}}, "fail-closed: run_command missing CommandLine")
expect("deny", {"toolCall": {"name": "run_command", "args": {"CommandLine": 42, "Cwd": WS}}}, "fail-closed: run_command non-string CommandLine")
expect("deny", {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls", "Cwd": 99}}}, "fail-closed: run_command non-string Cwd")
expect("deny", {"toolCall": {"name": "view_file", "args": {}}}, "fail-closed: view_file missing AbsolutePath")
expect("deny", {"toolCall": {"name": "write_to_file", "args": {"TargetFile": ""}}}, "fail-closed: write_to_file empty TargetFile")
expect("deny", {"toolCall": {"name": "replace_file_content", "args": {}}}, "fail-closed: replace_file_content missing TargetFile")
expect("deny", {"toolCall": {"name": "multi_replace_file_content", "args": {}}}, "fail-closed: multi_replace_file_content missing TargetFile")
expect("deny", {"toolCall": {"name": "grep_search", "args": {}}}, "fail-closed: grep_search missing SearchPath")

expect("allow", {"toolCall": {"name": "search_web", "args": {"query": "python"}}}, "unknown tool allowed: search_web")
expect("allow", {"toolCall": {"name": "list_dir", "args": {"DirectoryPath": WS}}}, "unknown tool allowed: list_dir")


def make_isolated_guard(name, mutate_fn):
    d = os.path.join(T, f"iso_{name}")
    os.makedirs(d, exist_ok=True)
    for fn in ("agy-guard", "agy-guard.json", "guard-bash.sh", "token-guard.py"):
        src = os.path.join(HERE, fn)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(d, fn))
    shutil.copytree(os.path.join(HERE, "token_guard"), os.path.join(d, "token_guard"))
    mutate_fn(d)
    return os.path.join(d, "agy-guard")


g_no_bash = make_isolated_guard("no_bash", lambda d: os.unlink(os.path.join(d, "guard-bash.sh")))
expect("deny", run_cmd_payload("git status"), "fail-closed: missing guard-bash.sh", guard_path=g_no_bash)

g_no_tg = make_isolated_guard("no_tg", lambda d: os.unlink(os.path.join(d, "token-guard.py")))
expect("deny", run_cmd_payload("git status"), "fail-closed: missing token-guard.py", guard_path=g_no_tg)

g_no_cfg = make_isolated_guard("no_cfg", lambda d: os.unlink(os.path.join(d, "agy-guard.json")))
expect("deny", run_cmd_payload("git status"), "fail-closed: missing agy-guard.json", guard_path=g_no_cfg)

def break_cfg(d):
    with open(os.path.join(d, "agy-guard.json"), "w", encoding="utf-8") as fh:
        fh.write("{bad json")
g_bad_cfg = make_isolated_guard("bad_cfg", break_cfg)
expect("deny", run_cmd_payload("git status"), "fail-closed: invalid agy-guard.json", guard_path=g_bad_cfg)


def write_stub(path, body):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, 0o755)


g_crash = make_isolated_guard("crash", lambda d: write_stub(os.path.join(d, "guard-bash.sh"), "#!/bin/bash\necho boom >&2\nexit 1\n"))
expect("deny", run_cmd_payload("git status"), "fail-closed: guard crashes (exit 1)", guard_path=g_crash)

g_json_deny = make_isolated_guard("json_deny", lambda d: write_stub(
    os.path.join(d, "token-guard.py"),
    '#!/bin/bash\nprintf \'{"decision":"deny","reason":"blocked via stdout json"}\'\nexit 0\n',
))
expect("deny", run_cmd_payload("git status"), "guard blocks via stdout JSON decision=deny", guard_path=g_json_deny, reason_sub="blocked via stdout json")

g_hook_deny = make_isolated_guard("hook_deny", lambda d: write_stub(
    os.path.join(d, "token-guard.py"),
    '#!/bin/bash\nprintf \'{"hookSpecificOutput":{"permissionDecision":"deny","permissionDecisionReason":"hook specific deny"}}\'\nexit 0\n',
))
expect("deny", run_cmd_payload("git status"), "guard blocks via stdout hookSpecificOutput deny", guard_path=g_hook_deny, reason_sub="hook specific deny")

g_long_err = make_isolated_guard("long_err", lambda d: write_stub(
    os.path.join(d, "guard-bash.sh"),
    "#!/usr/bin/env python3\nimport sys; sys.stderr.write('X' * 1200); sys.exit(2)\n",
))
expect("deny", run_cmd_payload("git status"), "guard stderr truncated to <= 600 chars", guard_path=g_long_err)

g_timeout = make_isolated_guard("timeout", lambda d: write_stub(os.path.join(d, "guard-bash.sh"), "#!/bin/bash\nsleep 5\nexit 0\n"))
expect("deny", run_cmd_payload("git status"), "fail-closed: guard timeout gives deny", guard_path=g_timeout, env_extra={"AGY_GUARD_TIMEOUT": "0.3"}, reason_sub="timed out")

# Verify default timeout in source is 8 seconds
with open(GUARD, encoding="utf-8") as fh:
    src_text = fh.read()
if re.search(r"DEFAULT_TIMEOUT\s*=\s*8(?:\.0)?\b", src_text):
    ok("default guard timeout is 8s")
else:
    bad("expected DEFAULT_TIMEOUT = 8 in agy-guard")

# ---------------------------------------------------------------------------
# 4. Secret reads/writes & production paths (file tools + shell + custom json)
# ---------------------------------------------------------------------------
for tool, field in (
    ("view_file", "AbsolutePath"),
    ("write_to_file", "TargetFile"),
    ("replace_file_content", "TargetFile"),
    ("multi_replace_file_content", "TargetFile"),
    ("grep_search", "SearchPath"),
):
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{WS}/.env"}}}, f"{tool} denies .env")
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{WS}/.env.local"}}}, f"{tool} denies .env.local")
    expect("allow", {"toolCall": {"name": tool, "args": {field: f"{WS}/.env.example"}}}, f"{tool} allows .env.example")
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{FAKE_HOME}/.ssh/id_rsa"}}}, f"{tool} denies ~/.ssh/id_rsa")
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{WS}/tls.pem"}}}, f"{tool} denies *.pem")
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{FAKE_HOME}/.config/gh/hosts.yml"}}}, f"{tool} denies gh hosts.yml")
    expect("deny", {"toolCall": {"name": tool, "args": {field: f"{FAKE_HOME}/.gemini/oauth_creds.json"}}}, f"{tool} denies ~/.gemini credentials")

for cmd, lbl in (
    ("cat .env", "shell: cat .env"),
    ("head -n 5 .env.production", "shell: head .env.production"),
    ("echo SECRET=1 >> .env", "shell: redirect write .env"),
    ("cat ~/.ssh/id_ed25519", "shell: cat ~/.ssh/id_ed25519"),
    ("cat $HOME/.ssh/id_rsa", "shell: cat $HOME/.ssh/id_rsa"),
    ("cd ~/.ssh && cat id_rsa", "shell: cd ~/.ssh && cat id_rsa"),
    ("openssl x509 -in server.pem -text", "shell: read *.pem"),
    ("cat ~/.config/gh/hosts.yml", "shell: cat gh hosts.yml"),
    ("cat ~/.gemini/oauth_creds.json", "shell: cat ~/.gemini oauth_creds"),
    ("python3 -c \"print(open('.env').read())\"", "shell: python open .env"),
    ("ssh prod-host 'cd /opt/myapp && git pull'", "shell: ssh prod folder git pull"),
    ("ssh prod-host 'echo x > /opt/myapp/app.conf'", "shell: ssh prod folder write"),
    ("scp app.py prod-host:/srv/app/", "shell: scp to /srv/ prod folder"),
    ("ls /opt/prod/service", "shell: default /opt/prod path"),
):
    expect("deny", run_cmd_payload(cmd), f"deny {lbl}")

expect("allow", run_cmd_payload("cat .env.example"), "allow shell: cat .env.example")
expect("allow", run_cmd_payload("ssh myhost 'uptime'"), "allow shell: read-only ssh without prod path")

# Custom owner entries in agy-guard.json
def add_owner_rules(d):
    p = os.path.join(d, "agy-guard.json")
    cfg = json.load(open(p, encoding="utf-8"))
    cfg["deny_paths"].append("/opt/custom-svc/**")
    cfg["deny_commands"].append("/opt/custom-svc")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

g_owner = make_isolated_guard("owner", add_owner_rules)
expect("deny", {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "/opt/custom-svc/config.yml"}}}, "owner deny_paths blocks file tool", guard_path=g_owner)
expect("deny", run_cmd_payload("ls /opt/custom-svc/current"), "owner deny_commands blocks shell", guard_path=g_owner)

# ---------------------------------------------------------------------------
# 5. Extra shell guards: rm -r outside Cwd, push main/master, any force push
# ---------------------------------------------------------------------------
expect("deny", run_cmd_payload(f"rm -r {T}/outside"), "deny rm -r outside workspace Cwd")
expect("deny", run_cmd_payload("rm -r ../outside"), "deny rm -r relative escape outside Cwd")
expect("deny", run_cmd_payload("rm -R ~/Documents"), "deny rm -R home dir")
expect("deny", run_cmd_payload(f"rm -r -f {T}/outside"), "deny split rm -r -f outside Cwd")
expect("deny", run_cmd_payload("rm -r ."), "deny rm -r workspace root itself")
expect("allow", run_cmd_payload("rm -r sub"), "allow rm -r inside workspace Cwd (without -f)")
expect("deny", run_cmd_payload("rm -rf ~/sub"), "deny rm -rf outside scratch (via guard-bash.sh; a /tmp workspace is scratch since T-129)")

expect("deny", run_cmd_payload("git push origin main"), "deny git push origin main")
expect("deny", run_cmd_payload("git push origin HEAD:refs/heads/main"), "deny git push HEAD:refs/heads/main")
expect("deny", run_cmd_payload("git push origin refs/heads/master"), "deny git push refs/heads/master")
expect("deny", run_cmd_payload("git push --force origin feat/x"), "deny git push --force")
expect("deny", run_cmd_payload("git push -f origin feat/x"), "deny git push -f")
expect("deny", run_cmd_payload("git push -uf origin feat/x"), "deny git push -uf")
expect("deny", run_cmd_payload("git push --force-with-lease origin feat/x"), "deny git push --force-with-lease")
expect("deny", run_cmd_payload("git push origin +feat/x"), "deny git push +refspec")
expect("allow", run_cmd_payload("git push origin feat/x"), "allow normal git push to feature branch")

# ---------------------------------------------------------------------------
# 6. Ordinary allowed operations (reads, edits, tests, git status, git commit in worktree)
# ---------------------------------------------------------------------------
expect("allow", {"toolCall": {"name": "view_file", "args": {"AbsolutePath": f"{WS}/README.md"}}}, "allow ordinary view_file")
expect("allow", {"toolCall": {"name": "write_to_file", "args": {"TargetFile": f"{WS}/new.py"}}}, "allow ordinary write_to_file")
expect("allow", {"toolCall": {"name": "replace_file_content", "args": {"TargetFile": f"{WS}/README.md"}}}, "allow ordinary replace_file_content")
expect("allow", {"toolCall": {"name": "multi_replace_file_content", "args": {"TargetFile": f"{WS}/README.md"}}}, "allow ordinary multi_replace_file_content")
expect("allow", {"toolCall": {"name": "grep_search", "args": {"SearchPath": WS}}}, "allow ordinary grep_search")
expect("allow", run_cmd_payload("git status"), "allow git status")
expect("allow", run_cmd_payload("pytest -q"), "allow pytest")
expect("allow", run_cmd_payload("npm test"), "allow npm test")
expect("allow", run_cmd_payload('git commit -m "feat: ordinary worktree commit"'), "allow git commit in worktree")

# ---------------------------------------------------------------------------
# 7. Sync invariant (Build #5): every PreToolUse guard registered for Claude
#    by install-laptop must be reached by agy-guard
# ---------------------------------------------------------------------------
sync_home = os.path.join(T, "sync_home")
os.makedirs(os.path.join(sync_home, ".gemini"), exist_ok=True)
inst_env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "AGENT_SETUP_ENV", "INSTALL_BIN_DIR", "GEMINI_CONFIG_DIR")}
inst_env["HOME"] = sync_home
ir = subprocess.run(["bash", os.path.join(REPO, "install-laptop")], env=inst_env, capture_output=True, text=True)
if ir.returncode != 0:
    bad(f"sync check: install-laptop failed (rc={ir.returncode}): {ir.stdout}{ir.stderr}")
else:
    claude_settings = json.load(open(os.path.join(sync_home, ".claude", "settings.json"), encoding="utf-8"))
    registered = set()
    for grp in claude_settings.get("hooks", {}).get("PreToolUse", []):
        for h in grp.get("hooks", []):
            cmd = h.get("command", "")
            parts = shlex.split(cmd)
            if parts:
                registered.add((os.path.basename(parts[0]), tuple(parts[1:])))
    if not registered:
        bad("sync check: install-laptop registered no PreToolUse guards for Claude")
    else:
        spy_dir = os.path.join(T, "sync_spy")
        shutil.copytree(os.path.join(sync_home, ".claude", "hooks"), spy_dir)
        spy_log = os.path.join(T, "sync_spy.log")
        for script_name, _ in registered:
            sp = os.path.join(spy_dir, script_name)
            write_stub(sp, f'#!/bin/bash\necho "{script_name} $*" >>"{spy_log}"\nexit 0\n')
        rc, out, err = call_guard(run_cmd_payload("git status"), guard_path=os.path.join(spy_dir, "agy-guard"))
        reached = set()
        if os.path.exists(spy_log):
            for ln in open(spy_log, encoding="utf-8"):
                parts = ln.strip().split()
                if parts:
                    reached.add((parts[0], tuple(parts[1:])))
        missing = registered - reached
        if rc != 0 or missing:
            bad(f"sync check: Claude PreToolUse guards not reached by agy-guard: {sorted(missing)} (reached={sorted(reached)})")
        else:
            ok(f"sync check: all {len(registered)} Claude PreToolUse guard(s) reached by agy-guard ({sorted(registered)})")

if fails:
    print(f"{fails} failed")
    sys.exit(1)
print("all passed")
PY
