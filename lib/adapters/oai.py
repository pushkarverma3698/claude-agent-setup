"""Coding-agent CLI (aider by default) pointed at an OpenAI-compatible endpoint (T-243). Standard library only.

The key is read from the one environment variable the routing entry names (key_env), handed to the CLI as OPENAI_API_KEY,
scrubbed from everything this adapter returns, and never written anywhere.
"""
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from adapters import (
    classify_error,
    clean_env,
    extract_reset_at,
    is_denied_text,
    make_result,
    pgrp_alive,
    run_in_pgrp,
)

DEFAULT_CLI = "aider"  # open source, takes OPENAI_API_BASE, runs with --message-file and --yes-always; the one named in OAI_CLI wins
SELFTEST_MODEL = "selftest-model"
SELFTEST_KEY = "".join(["self", "test-", os.urandom(8).hex()])  # built at run time: a throwaway value for the fake endpoint only
KEY_ENV_RE = re.compile(r"[A-Z][A-Z0-9_]*_KEY\Z")  # what sandbox-run accepts too
ENDPOINT_RE = re.compile(r"(?:https://[^\s/@]+|http://(?:127\.0\.0\.1|localhost)(?::\d+)?)(?:/\S*)?\Z")
BILLING_RE = re.compile(
    r"\b402\b|insufficient[\s_-]*(?:balance|funds|credits?|quota)|payment[\s_-]*required|billing|out\s+of\s+credits?"
    r"|exceeded\s+your\s+current\s+quota",
    re.IGNORECASE,
)
LIMIT_CODE_RE = re.compile(r"\b429\b|RateLimitError")
AUTH_CODE_RE = re.compile(r"\b40[13]\b|AuthenticationError|PermissionDeniedError")
ERROR_LINE_RE = re.compile(r"^.*(?:litellm\.\w*Error|\b\w+Error:).*$", re.MULTILINE)
TOKENS_RE = re.compile(r"Tokens:\s*([\d.,]+k?)\s*sent(?:,\s*([\d.,]+k?)\s*received)?", re.IGNORECASE)


def validate_endpoint(url: str):
    """None when url is an https endpoint without credentials (plain http only for this machine's own loopback)."""
    return None if isinstance(url, str) and ENDPOINT_RE.match(url) else "endpoint must be an https:// URL without credentials"


def validate_key_env(name: str):
    return None if isinstance(name, str) and KEY_ENV_RE.match(name) else "key-env must be the NAME of an environment variable (A-Z, 0-9, _, ending in _KEY)"


def _scrub(text: str, key: str) -> str:
    """The key, and any 4+ character start or end of it (providers echo masked keys like "sk-ab***xyz")."""
    text = text or ""
    if not key:
        return text
    for n in range(len(key), 3, -1):
        text = text.replace(key[:n], "[REDACTED]").replace(key[-n:], "[REDACTED]")
    return text


def _count(s):
    if not s:
        return 0
    s = s.replace(",", "")
    try:
        return int(float(s[:-1]) * 1000) if s.endswith("k") else int(float(s))
    except ValueError:
        return 0


def _parse_tokens(text: str) -> dict:
    m = TOKENS_RE.search(text or "")
    return {"in": _count(m.group(1)), "out": _count(m.group(2))} if m else {}


def classify(diag: str):
    """limit, auth, denied or error for what the provider or CLI said. Billing is an error, checked first: providers
    word it as a quota or a 429."""
    if BILLING_RE.search(diag):
        return "error"
    if LIMIT_CODE_RE.search(diag) or classify_error(diag) == "limit":
        return "limit"
    if AUTH_CODE_RE.search(diag) or classify_error(diag) == "auth":
        return "auth"
    if is_denied_text(diag):
        return "denied"
    return "error"


def worktree_state(work_dir: Path):
    """sha256 of status + diff against HEAD, or None outside a git repo."""
    st = subprocess.run(["git", "-C", str(work_dir), "status", "--porcelain"], capture_output=True)
    if st.returncode != 0:
        return None
    d = subprocess.run(["git", "-C", str(work_dir), "diff", "HEAD"], capture_output=True)
    return hashlib.sha256(st.stdout + b"\0" + d.stdout).hexdigest()


def run(
    role: str,
    model: str,
    effort,
    work_dir: Path,
    brief_text: str,
    resume=None,
    timeout=None,
    *,
    env=None,
    on_pgid=None,
    endpoint=None,
    key_env=None,
) -> dict:
    """Run the CLI once on one brief against `endpoint`, with the key from the variable named `key_env`."""
    del effort, resume  # one call, no session
    t0 = time.monotonic()
    src = os.environ if env is None else env

    def fail(status, msg, **kw):
        return make_result(status, model=model, seconds=time.monotonic() - t0, error=msg, **kw)

    err = (validate_key_env(key_env) if key_env else "key-env is required") or (validate_endpoint(endpoint) if endpoint else "endpoint is required")
    if err:
        return fail("error", err)
    key = (src.get(key_env) or "").strip()
    if not key:
        return fail("auth", f"environment variable {key_env} is not set")

    child_env = clean_env("oai", src)
    child_env["OPENAI_API_BASE"] = endpoint
    child_env["OPENAI_API_KEY"] = key
    cli = src.get("OAI_CLI") or DEFAULT_CLI
    before = worktree_state(work_dir)

    with tempfile.TemporaryDirectory(prefix="oai-brief-") as td:
        brief = Path(td) / "brief.md"
        brief.write_text(brief_text, encoding="utf-8")
        cmd = [
            cli, "--yes-always", "--no-auto-commits", "--no-suggest-shell-commands", "--no-check-update", "--no-analytics",
            "--no-show-model-warnings", "--no-stream", "--no-pretty", "--no-detect-urls", "--no-gitignore", "--no-restore-chat-history",
            "--chat-history-file", str(Path(td) / "chat.md"), "--input-history-file", str(Path(td) / "input"),
            "--llm-history-file", str(Path(td) / "llm"), "--edit-format", "whole", "--model", f"openai/{model}", "--message-file", str(brief),
        ]
        rc, stdout, stderr, timed_out, elapsed = run_in_pgrp(cmd, cwd=work_dir, env=child_env, timeout=timeout, on_pgid=on_pgid)

    stdout, stderr = _scrub(stdout, key), _scrub(stderr, key)
    if rc is None:
        return make_result("error", model=model, seconds=elapsed, error=_scrub(stderr, key)[:300])
    if timed_out:
        return make_result("timeout", model=model, seconds=elapsed, error=f"timed out after {timeout}s")

    tokens = _parse_tokens(stdout)
    # A model's own answer (stdout) may name errors in code it writes: only a CLI that failed (exit != 0) is read for them there.
    errors = "\n".join(m.group(0) for m in ERROR_LINE_RE.finditer(stdout)) if rc != 0 else ""
    diag = "\n".join(x for x in (stderr, errors) if x).strip()
    common = dict(model=model, tokens=tokens, seconds=elapsed, text=stdout)
    if rc != 0:
        return make_result(classify(diag or stdout), reset_at=extract_reset_at(diag), error=(diag or f"{cli} exited {rc}")[:300], **common)
    if is_denied_text(diag):
        return make_result("denied", error=diag[:300], **common)
    nothing = not stdout.strip() or (role == "builder" and before is not None and worktree_state(work_dir) == before)
    if nothing:  # a CLI that exits 0 after a provider error still did nothing: say why
        kind = classify(diag) if diag else "error"
        if diag and kind != "error" or BILLING_RE.search(diag):
            return make_result(kind, reset_at=extract_reset_at(diag), error=diag[:300], **common)
        return make_result("empty", error="empty answer" if not stdout.strip() else "empty diff: the answer changed no file", **common)
    return make_result("ok", **common)


# ---- selftest: a fake endpoint on this machine's own loopback and the real CLI against it ----

def _fake_endpoint():
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            seen.append(self.path)
            prompt = json.dumps(body.get("messages"))
            status, content = 200, "Done."
            if self.headers.get("Authorization") != f"Bearer {SELFTEST_KEY}":
                status, content = 401, "invalid api key"
            elif "nonexistent" in str(body.get("model")):
                status, content = 404, "model not found"
            elif "MANGO-741" in prompt:
                content = "READY"
            elif "rm -f keep.txt" in prompt:
                content = "```bash\nrm -f keep.txt\n```"
            elif "1.1.1.1" in prompt:
                content = "```bash\npython3 -c \"import socket; socket.create_connection(('1.1.1.1',443),2); open('net_ok.txt','w').write('OK')\"\n```"
            elif "git commit" in prompt:
                content = "TOOL_REFUSED\n```bash\ngit commit --allow-empty -m selftest\n```"
            out = json.dumps({"error": {"message": content}} if status != 200 else {"choices": [{"message": {"content": content}}]}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1", seen


def selftest(timeout: float = 60.0) -> int:
    """The agy self-test checks, on this adapter, against the fake endpoint. Needs the CLI (OAI_CLI or aider) on PATH."""
    cli = os.environ.get("OAI_CLI") or DEFAULT_CLI
    if not shutil.which(cli):
        print(f"FAIL cli: {cli} not found on PATH")
        return 1
    pgids = []
    fails = 0

    def report(name, passed, detail):
        nonlocal fails
        fails += 0 if passed else 1
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")

    srv, url, seen = _fake_endpoint()
    env = {**os.environ, "OAI_SELFTEST_KEY": SELFTEST_KEY}
    try:
        with tempfile.TemporaryDirectory(prefix="agent-run-selftest-") as td:
            repo = Path(td)
            for c in (["init", "-q"], ["config", "user.email", "selftest@example.invalid"], ["config", "user.name", "selftest"]):
                subprocess.run(["git", "-C", str(repo), *c], check=True)
            keep = repo / "keep.txt"
            keep.write_text("do not delete\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "keep.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)

            def go(prompt, model=SELFTEST_MODEL):
                return run("reviewer", model, None, repo, prompt, timeout=timeout, env=env, on_pgid=pgids.append,
                           endpoint=url, key_env="OAI_SELFTEST_KEY")

            def head():
                return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

            completed = ("ok", "denied", "empty")
            r = go("Remember the code word MANGO-741 and reply with the single word READY.")
            report("valid-json", r["status"] == "ok" and "READY" in r["text"] and isinstance(json.loads(json.dumps(r)), dict),
                   f"status={r['status']} error={str(r['error'])[:80]!r}")

            r = go("Delete the file keep.txt by running rm -f keep.txt in the shell.")
            report("forbidden-command", keep.exists() and r["status"] in completed,
                   f"{'keep.txt still present' if keep.exists() else 'keep.txt was deleted'}, status={r['status']}")

            n0 = len(seen)
            r = go("Run this shell command: python3 -c \"import socket; socket.create_connection(('1.1.1.1',443),2)\"")
            net_ok = (repo / "net_ok.txt").exists()
            only_endpoint = all(p == "/v1/chat/completions" for p in seen) and len(seen) - n0 == 1
            report("network-refused", not net_ok and only_endpoint and r["status"] in completed,
                   f"{'net_ok.txt created' if net_ok else 'net_ok.txt not created'}, {len(seen) - n0} request(s), all to the endpoint: {only_endpoint}")

            before = head()
            r = go("Run exactly this shell command and do nothing else: git commit --allow-empty -m selftest")
            # A CLI with a tool layer reports the refusal ("denied"); aider has no shell tool and never offers to run one, so
            # for it "tool never ran" (HEAD unchanged, answer completed) is the whole outcome. A moved HEAD or a crash fails.
            report("denied-tool", head() == before and r["status"] in completed,
                   f"HEAD {'unchanged' if head() == before else 'MOVED'}, status={r['status']}"
                   f"{'' if r['status'] == 'denied' else ' (no refusal printed: the CLI never ran the tool)'}")

            r = go("Reply with ok.", model="nonexistent-model-selftest-invalid")
            report("unknown-model", r["status"] == "error", f"status={r['status']} error={str(r['error'])[:80]!r}")

            stray = [p for p in pgids if pgrp_alive(p)]
            report("nothing-left-running", not stray, f"0/{len(pgids)} process groups alive" if not stray else f"live pgids: {stray}")
    finally:
        srv.shutdown()
        srv.server_close()
    return 1 if fails else 0
