#!/usr/bin/env python3
"""claude-login against a fake claude and a fake systemctl, over a socketpair. No network, no real account.
Usage: python3 routines/tests/test_claude_login.py"""
import json, os, signal, socket, stat, subprocess, sys, tempfile, time, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "claude-login")
EMAIL = "someone@example.invalid"
CODE = "THECODE-123#state-456"
TOKEN = "SECRET-TOKEN-VALUE"
URL = "https://claude.ai/oauth/authorize?code=true&state=SECRETSTATE"

FAKE_CLAUDE = r'''#!%(py)s
import json, os, subprocess, sys, time
root = os.environ["FAKE_ROOT"]
home = os.environ["HOME"]
d = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
cred = os.path.join(d, ".credentials.json")
def out(s):
    sys.stdout.write(s); sys.stdout.flush()
def load():
    try:
        return json.load(open(cred)).get("claudeAiOauth")
    except Exception:
        return None
a = sys.argv[1:]
if a[:2] == ["auth", "status"]:
    o = load()
    if os.environ.get("FAKE_BREAK_LIVE") and o and o.get("accessToken") == "%(token)s" and d.startswith(home):
        o = None
    if os.environ.get("FAKE_BREAK_TEMP") and not d.startswith(home):
        o = None
    if not o:
        out(json.dumps({"loggedIn": False})); sys.exit(1)
    out(json.dumps({"loggedIn": True, "email": o["_email"], "loginExpiresAt": o["_exp"]})); sys.exit(0)
if a[:2] == ["auth", "logout"]:
    open(os.path.join(root, "logout.log"), "a").write("logout\n")
    try: os.unlink(cred)
    except OSError: pass
    sys.exit(0)
if a[:2] == ["auth", "login"]:
    open(os.path.join(root, "login.pid"), "w").write(str(os.getpid()))
    open(os.path.join(root, "login.dir"), "w").write(d)
    open(os.path.join(root, "login.args"), "w").write(" ".join(a))
    gc = subprocess.Popen(["sleep", "300"])
    open(os.path.join(root, "grandchild.pid"), "w").write(str(gc.pid))
    url = os.environ.get("FAKE_URL", "%(url)s")
    out("Opening browser to sign in...\nIf it does not open, visit:\n"); time.sleep(0.1)
    out(url[:25]); time.sleep(0.1)
    out(url[25:] + "\nPaste code here if prompted > ")   # no trailing newline
    for line in sys.stdin:
        c = line.strip()
        open(os.path.join(root, "codes.log"), "a").write(c + "\n")
        if "#" not in c:
            # the real claude (2.1.332) prints this on stderr when it has no terminal
            sys.stderr.write("That doesn't look like the full code. Copy all of it, including the # in the middle.\n"); sys.stderr.flush(); continue
        if c.startswith("bad#"):
            out("Couldn't log in: invalid code\n"); sys.exit(1)
        os.makedirs(d, exist_ok=True)
        json.dump({"claudeAiOauth": {"accessToken": "%(token)s", "_email": os.environ.get("FAKE_SIGNIN_EMAIL", "%(email)s"),
                  "_exp": "2099-01-01T00:00:00Z"}}, open(cred, "w"))
        out("Logged in.\n"); sys.exit(0)
    sys.exit(1)
sys.exit(2)
'''

FAKE_SYSTEMCTL = r'''#!%(py)s
import os, sys
root = os.environ["FAKE_ROOT"]
a = sys.argv[1:]
if a[0] == "list-units":
    pre = a[1].rstrip("*")
    for l in open(os.path.join(root, "units")).read().splitlines():
        if l.startswith(pre): print(l + " loaded active running Claude Remote Control")
elif a[0] == "show":
    print(open(os.path.join(root, "pid-" + a[-1])).read().strip())
elif a[0] == "restart":
    assert a[1] == "--no-block"
    open(os.path.join(root, "restarts"), "a").write(a[2] + "\n")
'''


def alive(pid):
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(r) and not r.startswith("Z")


def gone(pid, secs=5):
    end = time.time() + secs
    while time.time() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


class Conn:
    """One server process on a socketpair; the reader keeps its own buffer so two lines in one recv are both seen."""
    def __init__(self, env, first=None):
        self.sock, theirs = socket.socketpair()
        self.proc = subprocess.Popen([sys.executable, BIN], stdin=theirs, stdout=theirs, stderr=subprocess.PIPE, env=env)
        theirs.close()
        self.buf = b""
        if first is not None:
            self.send(first)

    def send(self, o):
        self.sock.sendall((o if isinstance(o, bytes) else json.dumps(o).encode() + b"\n"))

    def recv(self, timeout=10):
        self.sock.settimeout(timeout)
        while b"\n" not in self.buf:
            d = self.sock.recv(4096)
            if not d:
                return None
            self.buf += d
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def finish(self, timeout=10):
        self.sock.close()
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill(); self.proc.wait()
            raise AssertionError("server did not exit")
        err = self.proc.stderr.read().decode()
        self.proc.stderr.close()
        return err


class T(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cl-test-")
        r = self.root
        self.home = os.path.join(r, "home"); os.makedirs(self.home)
        os.makedirs(os.path.join(r, "tmp"))
        for name, body in (("claude", FAKE_CLAUDE), ("systemctl", FAKE_SYSTEMCTL)):
            p = os.path.join(r, name)
            self.put(p, body % {"py": sys.executable, "token": TOKEN, "email": EMAIL, "url": URL})
            os.chmod(p, 0o755)
        self.put(os.path.join(r, "units"), "claude-remote@main:work.service\nclaude-remote@main:acme.service\nclaude-remote@alt:x.service\n")
        for u, pids in (("main:work", (100, 101, 102)), ("main:acme", (200, 201, None)), ("alt:x", (300, 301, None))):
            self.put(os.path.join(r, "pid-claude-remote@%s.service" % u), str(pids[0]))
            for child, parent in ((pids[1], pids[0]), (pids[2], pids[1])):
                if child:
                    os.makedirs(os.path.join(r, "proc", str(child)), exist_ok=True)
                    self.put(os.path.join(r, "proc", str(child), "stat"), "%d (claude) S %d 1 1 0" % (child, parent))
        self.env = {"PATH": os.environ["PATH"], "FAKE_ROOT": r, "TMPDIR": os.path.join(r, "tmp"),
                    "CLAUDE_LOGIN_CLAUDE": os.path.join(r, "claude"), "CLAUDE_LOGIN_HOME": self.home,
                    "CLAUDE_LOGIN_SYSTEMCTL": os.path.join(r, "systemctl"), "CLAUDE_LOGIN_LOCKDIR": os.path.join(r, "locks"),
                    "CLAUDE_LOGIN_STATE": os.path.join(r, "state"),
                    "AGENT_ACCOUNTS_ENV": os.path.join(r, "no-routines.env"), "AGENT_ACCOUNTS_EXTRA": os.path.join(r, "no-accounts.list"),  # not the host's real agy/deepseek accounts
                    "CLAUDE_LOGIN_AGY_USERS": "",  # isolate from host /etc/passwd agy-* users when run-changed.sh runs on VPS
                    "CLAUDE_LOGIN_PROC": os.path.join(r, "proc"), "CLAUDE_LOGIN_TIMEOUT": "30"}
        self.conns = []
        self.addCleanup(self.cleanup)

    @staticmethod
    def put(path, text):
        with open(path, "w") as f:
            f.write(text)

    @staticmethod
    def rb(path):
        with open(path, "rb") as f:
            return f.read()

    def cleanup(self):
        for c in self.conns:
            if c.proc.poll() is None:
                c.proc.kill(); c.proc.wait()
        for f in ("login.pid", "grandchild.pid"):
            try:
                os.kill(int(self.read(f)[0]), signal.SIGKILL)
            except (OSError, ValueError, IndexError):
                pass

    def conn(self, first, **env):
        c = Conn(dict(self.env, **env), first)
        self.conns.append(c)
        return c

    def profile(self, name="main", live=True, exp="2099-01-01T00:00:00Z", extra=None, email=EMAIL):
        d = os.path.join(self.home, ".claude" if name == "main" else ".claude-" + name)
        os.makedirs(d, exist_ok=True)
        cj = os.path.join(self.home, ".claude.json") if name == "main" else os.path.join(d, ".claude.json")
        self.put(cj, json.dumps({"oauthAccount": {"emailAddress": email}}))
        path = os.path.join(d, ".credentials.json")
        if live:
            body = dict(extra or {})
            body["claudeAiOauth"] = {"accessToken": "OLD-TOKEN", "_email": email, "_exp": exp}
            with open(path, "w") as f:
                json.dump(body, f)
            os.chmod(path, 0o600)
        return path

    def read(self, name):
        try:
            with open(os.path.join(self.root, name)) as f:
                return f.read().split()
        except OSError:
            return []

    def restarts(self):
        return sorted(self.read("restarts"))

    def assert_clean(self, err):
        for secret in (CODE, "THECODE", TOKEN, "SECRETSTATE", "oauth", "claude.ai", EMAIL, "example.invalid", "evil"):
            self.assertNotIn(secret, err)

    def assert_no_leftovers(self):
        self.assertEqual(os.listdir(os.path.join(self.root, "tmp")), [])
        for f in ("login.pid", "grandchild.pid"):
            if os.path.exists(os.path.join(self.root, f)):
                self.assertTrue(gone(int(self.read(f)[0])), f + " still alive")

    def to_link(self, c):
        ev = c.recv()
        self.assertEqual(ev["event"], "link")
        return ev

    # ---- tests
    def test_status(self):
        self.profile("main", extra=None)
        self.profile("alt", live=False)
        c = self.conn({"op": "status"})
        ev = c.recv()
        self.assertEqual(ev, {"event": "status", "accounts": [
            {"profile": "main", "email": EMAIL, "loggedIn": True, "loginExpiresAt": "2099-01-01T00:00:00Z"},
            {"profile": "alt", "email": EMAIL, "loggedIn": False, "loginExpiresAt": None},
            {"profile": "alt2", "email": None, "loggedIn": False, "loginExpiresAt": None}]})
        self.assertIsNone(c.recv())
        self.assert_clean(c.finish())

    def test_happy_path_keeps_other_keys_and_restarts_only_idle(self):
        path = self.profile("main", extra={"mcpOAuth": {"k": "v"}})
        c = self.conn({"op": "login", "profile": "main"})
        ev = self.to_link(c)
        self.assertEqual(ev["url"], URL)
        self.assertEqual(ev["email"], EMAIL)
        self.assertTrue(0 < ev["expiresInSec"] <= 30)
        self.assertIn("--email " + EMAIL, " ".join(self.read("login.args")))
        c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "done", "loginExpiresAt": "2099-01-01T00:00:00Z", "restarted": 1, "busy": 1})
        self.assertIsNone(c.recv())
        self.assert_clean(c.finish())
        saved = json.loads(self.rb(path))
        self.assertEqual(saved["mcpOAuth"], {"k": "v"})
        self.assertEqual(saved["claudeAiOauth"]["accessToken"], TOKEN)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertTrue(os.path.exists(os.path.join(self.root, "state", "main")))
        self.assertEqual(self.restarts(), ["claude-remote@main:acme.service"])  # the one with a session stays, other profiles untouched
        self.assert_no_leftovers()

    def test_ended_login_restarts_all_of_that_profile(self):
        self.profile("main", exp="2001-01-01T00:00:00Z")
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "done", "loginExpiresAt": "2099-01-01T00:00:00Z", "restarted": 2, "busy": 0})
        self.assert_clean(c.finish())
        self.assertEqual(self.restarts(), ["claude-remote@main:acme.service", "claude-remote@main:work.service"])

    def test_signed_out_profile_without_a_file_is_created_0600(self):
        path = self.profile("alt", live=False)
        c = self.conn({"op": "login", "profile": "alt"})
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv()["event"], "done")
        self.assert_clean(c.finish())
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(self.restarts(), ["claude-remote@alt:x.service"])

    def test_incomplete_then_good_code_and_two_lines_in_one_write(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c)
        c.send({"op": "code", "code": "nohash"})
        self.assertEqual(c.recv(), {"event": "incomplete"})
        # a second request line arriving in the same segment as the first must not be lost
        c.send(json.dumps({"op": "code", "code": "stillnohash"}).encode() + b"\n" + json.dumps({"op": "code", "code": CODE}).encode() + b"\n")
        self.assertEqual(c.recv(), {"event": "incomplete"})
        self.assertEqual(c.recv()["event"], "done")
        self.assert_clean(c.finish())

    def test_cut_off_or_wrapped_codes_are_fixed_or_held_back_and_the_attempt_survives(self):
        st = "S" * 43
        url = "https://claude.ai/oauth/authorize?code=true&state=" + st
        good = "G" * 40 + "#" + st
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"}, FAKE_URL=url)
        self.to_link(c)
        for cut in ("G" * 40 + "#", "G" * 40 + "#" + st[:17], "#" + st):   # a phone's word-select stops at the #
            c.send({"op": "code", "code": cut})
            self.assertEqual(c.recv(), {"event": "incomplete"}, cut)
        self.assertFalse(os.path.exists(os.path.join(self.root, "codes.log")))   # none of them reached claude
        c.send({"op": "code", "code": "\u200b\u201c".replace("\u201c", '"') + good[:20] + " " + good[20:] + '"\n'})
        self.assertEqual(c.recv()["event"], "done")
        self.assertEqual(self.rb(os.path.join(self.root, "codes.log")).decode().split(), [good])
        err = c.finish()
        self.assertIn("incomplete cut_off state=prefix", err)
        self.assertIn("code state=match", err)
        self.assertNotIn("G" * 10, err)
        self.assert_clean(err)

    def test_rejected_code_leaves_live_file_identical(self):
        path = self.profile("main")
        before = self.rb(path)
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c); c.send({"op": "code", "code": "bad#1"})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "rejected"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assert_no_leftovers()

    def test_wrong_account_leaves_live_file_identical(self):
        path = self.profile("main")
        before = self.rb(path)
        c = self.conn({"op": "login", "profile": "main"}, FAKE_SIGNIN_EMAIL="other@example.invalid")
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "wrong_account"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assertEqual(self.read("logout.log"), ["logout"])
        self.assertEqual(self.restarts(), [])
        self.assert_no_leftovers()

    def test_no_login_after_a_good_code_is_not_called_a_wrong_account(self):
        path = self.profile("main")
        before = self.rb(path)
        c = self.conn({"op": "login", "profile": "main"}, FAKE_BREAK_TEMP="1")
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "not_saved"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assertEqual(self.restarts(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "state", "main")))

    def test_email_compare_ignores_case(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"}, FAKE_SIGNIN_EMAIL=EMAIL.upper())
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv()["event"], "done")
        c.finish()

    def test_not_saved_restores_the_old_file(self):
        path = self.profile("main", extra={"keep": 1})
        before = self.rb(path)
        c = self.conn({"op": "login", "profile": "main"}, FAKE_BREAK_LIVE="1")
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "not_saved"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assertEqual(self.restarts(), [])

    def test_not_saved_without_an_old_file_leaves_none(self):
        path = self.profile("alt", live=False)
        c = self.conn({"op": "login", "profile": "alt"}, FAKE_BREAK_LIVE="1")
        self.to_link(c); c.send({"op": "code", "code": CODE})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "not_saved"})
        c.finish()
        self.assertFalse(os.path.exists(path))

    def test_timeout(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"}, CLAUDE_LOGIN_TIMEOUT="2")
        self.to_link(c)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "expired"})
        self.assert_clean(c.finish())
        self.assert_no_leftovers()

    def test_client_disconnect_kills_child_and_removes_temp(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c)
        self.assertTrue(os.listdir(os.path.join(self.root, "tmp")))
        self.assert_clean(c.finish())
        self.assert_no_leftovers()

    def test_sigterm_kills_child_and_removes_temp(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c)
        c.proc.send_signal(signal.SIGTERM)
        c.proc.wait(timeout=10)
        self.assert_clean(c.proc.stderr.read().decode())
        self.assert_no_leftovers()

    def test_second_attempt_on_same_profile_is_busy(self):
        self.profile("main"); self.profile("alt")
        a = self.conn({"op": "login", "profile": "main"})
        self.to_link(a)
        b = self.conn({"op": "login", "profile": "main"})
        self.assertEqual(b.recv(), {"event": "failed", "reason": "busy"})
        self.assert_clean(b.finish())
        other = self.conn({"op": "login", "profile": "alt"})   # another profile is not blocked
        self.assertEqual(other.recv()["event"], "link")
        other.finish(); a.finish()

    def test_bad_requests(self):
        self.profile("main")
        for raw in (json.dumps({"op": "login", "profile": "../main"}).encode() + b"\n",
                    json.dumps({"op": "login", "profile": "root"}).encode() + b"\n",
                    json.dumps({"op": "nope"}).encode() + b"\n",
                    b"{not json\n", b"[1]\n", b"\n",
                    b"x" * 9000 + b"\n", b"x" * 9000):
            c = self.conn(raw)
            self.assertEqual(c.recv(), {"event": "failed", "reason": "bad_request"}, raw[:30])
            self.assert_clean(c.finish())
        self.assertFalse(os.path.exists(os.path.join(self.root, "login.pid")))

    def test_bad_code_message_cancels(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"})
        self.to_link(c); c.send(b"garbage\n")
        self.assertEqual(c.recv(), {"event": "failed", "reason": "bad_request"})
        c.finish(); self.assert_no_leftovers()

    def test_foreign_url_is_refused(self):
        for url in ("https://evil.example/oauth/authorize?x=1", "http://claude.ai/oauth/authorize",
                    "https://claude.ai.evil.example/a", "https://user@claude.ai@evil.example/a"):
            self.profile("main")
            c = self.conn({"op": "login", "profile": "main"}, FAKE_URL=url)
            self.assertEqual(c.recv(), {"event": "failed", "reason": "unavailable"}, url)
            self.assert_clean(c.finish())
            self.assert_no_leftovers()

    def test_claude_gives_no_link(self):
        self.profile("main")
        c = self.conn({"op": "login", "profile": "main"}, CLAUDE_LOGIN_CLAUDE="/bin/false")
        self.assertEqual(c.recv(), {"event": "failed", "reason": "unavailable"})
        c.finish()

    def test_unlisted_profile_refused_and_status_follows_claude_profiles(self):
        self.profile("main")
        self.profile("alt")
        c = self.conn({"op": "status"}, CLAUDE_PROFILES="main g1:agy")
        ev = c.recv()
        self.assertEqual([(a["profile"], a.get("harness", "claude")) for a in ev["accounts"]], [("main", "claude"), ("g1", "agy")])
        self.assert_clean(c.finish())
        for rejected in ("alt", "alt2", "nope"):
            c = self.conn({"op": "login", "profile": rejected}, CLAUDE_PROFILES="main g1:agy")
            self.assertEqual(c.recv(), {"event": "failed", "reason": "bad_request"}, rejected)
            self.assert_clean(c.finish())

    def _make_fake_agy(self):
        fake_sandbox = r'''#!%(py)s
import os, subprocess, sys
# Parse: --user U --timeout T -- CMD...
args = sys.argv[1:]
user = args[args.index("--user") + 1]
cmd = args[args.index("--") + 1:]
env = dict(os.environ, FAKE_AGY_USER=user)
sys.exit(subprocess.call(cmd, env=env))
'''
        fake_agy = r'''#!%(py)s
import os, sys, time
root = os.environ["FAKE_ROOT"]
user = os.environ["FAKE_AGY_USER"]
state_file = os.path.join(root, "agy-state-" + user)
a = sys.argv[1:]
if a == ["login", "--status"]:
    if os.path.exists(state_file):
        email = open(state_file).read().strip()
        sys.stdout.write("Signed in as %s (Google OAuth).\n" % email)
        sys.exit(0)
    sys.stdout.write("Error: not signed in; run 'agy login' to sign in\n")
    sys.exit(1)
if a == ["login", "--no-browser"]:
    url = os.environ.get("FAKE_AGY_URL", "https://accounts.google.com/o/oauth2/auth?client_id=123&state=AGYSTATE")
    sys.stdout.write("Open this URL in a browser to sign in with Google:\n\n  %s\n\nPaste the authorization code (or full callback URL) and press Enter:\n" % url)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        sys.exit(1)
    code = line.strip()
    open(os.path.join(root, "agy-codes.log"), "a").write(code + "\n")
    if os.environ.get("FAKE_AGY_VERIFY"):
        sys.stdout.write("Error: Account verification is required for your personal Antigravity plan. (https://accounts.google.com/v3/signin/continue?plt=SECRET)\n")
        sys.exit(1)
    if code.startswith("bad"):
        sys.stdout.write("Error: token exchange failed: invalid_grant\n")
        sys.exit(1)
    if not os.environ.get("FAKE_AGY_NO_SAVE"):
        open(state_file, "w").write(os.environ.get("FAKE_AGY_EMAIL", "agy2@example.invalid"))
    sys.stdout.write("Signed in successfully.\n")
    sys.exit(0)
sys.exit(2)
'''
        sb = os.path.join(self.root, "sandbox-run")
        agy = os.path.join(self.root, "agy")
        self.put(sb, fake_sandbox.replace("%(py)s", sys.executable))
        self.put(agy, fake_agy.replace("%(py)s", sys.executable))
        os.chmod(sb, 0o755)
        os.chmod(agy, 0o755)
        return {"CLAUDE_LOGIN_SANDBOX": sb, "CLAUDE_LOGIN_AGY": agy}

    def test_agy_status_and_happy_login(self):
        extra = self._make_fake_agy()
        self.put(os.path.join(self.root, "agy-state-agy-1"), "agy1@example.invalid")
        c = self.conn({"op": "status"}, CLAUDE_PROFILES="main agy-1:agy", CLAUDE_LOGIN_AGY_USERS="agy-1 agy-2", **extra)
        ev = c.recv()
        by_p = {a["profile"]: a for a in ev["accounts"]}
        self.assertEqual(by_p["agy-1"], {"profile": "agy-1", "harness": "agy", "email": "agy1@example.invalid", "loggedIn": True, "loginExpiresAt": None})
        self.assertEqual(by_p["agy-2"], {"profile": "agy-2", "harness": "agy", "email": None, "loggedIn": False, "loginExpiresAt": None})
        self.assert_clean(c.finish())

        c = self.conn({"op": "login", "profile": "agy-2"}, CLAUDE_PROFILES="main agy-1:agy", CLAUDE_LOGIN_AGY_USERS="agy-2", **extra)
        link = c.recv()
        self.assertEqual(link["event"], "link")
        self.assertEqual(link["harness"], "agy")
        self.assertEqual(link["email"], "")
        self.assertTrue(link["url"].startswith("https://accounts.google.com/o/oauth2/auth"))
        c.send({"op": "code", "code": "4/0Abco6UmSECRET_AGY_CODE_123456"})
        done = c.recv()
        self.assertEqual(done, {"event": "done", "loginExpiresAt": None, "restarted": 0, "busy": 0, "harness": "agy", "profile": "agy-2"})
        err = c.finish()
        self.assertNotIn("SECRET_AGY_CODE", err)
        self.assertNotIn("agy2@example.invalid", err)
        self.assertNotIn("accounts.google.com", err)

    def test_agy_callback_url_and_verification_required_and_foreign_url(self):
        extra = self._make_fake_agy()
        # Full callback URL works
        c = self.conn({"op": "login", "profile": "agy-2"}, CLAUDE_PROFILES="agy-2:agy", **extra)
        self.assertEqual(c.recv()["event"], "link")
        cb_url = "https://antigravity.google/oauth-callback?code=4/0Abco6UmCALLBACK_CODE_999&state=AGYSTATE"
        c.send({"op": "code", "code": cb_url})
        self.assertEqual(c.recv()["event"], "done")
        c.finish()
        with open(os.path.join(self.root, "agy-codes.log")) as f:
            self.assertIn(cb_url, f.read())

        # Verification required
        c = self.conn({"op": "login", "profile": "agy-2"}, CLAUDE_PROFILES="agy-2:agy", FAKE_AGY_VERIFY="1", **extra)
        self.assertEqual(c.recv()["event"], "link")
        c.send({"op": "code", "code": "4/0Abco6UmVERIFY_CODE_12345"})
        self.assertEqual(c.recv(), {"event": "failed", "reason": "verification_required"})
        err = c.finish()
        self.assertNotIn("SECRET", err)

        # Foreign URL refused (even accounts.google.com outside /o/oauth2/)
        for bad_url in ("https://evil.example/o/oauth2/auth", "https://accounts.google.com/ServiceLogin"):
            c = self.conn({"op": "login", "profile": "agy-2"}, CLAUDE_PROFILES="agy-2:agy", FAKE_AGY_URL=bad_url, **extra)
            self.assertEqual(c.recv(), {"event": "failed", "reason": "unavailable"}, bad_url)
            c.finish()

    def test_add_deepseek_claude_and_agy_backup_accounts(self):
        extra_list = os.path.join(self.root, "accounts.list")
        keydir = os.path.join(self.root, "keys")
        # 1. Add deepseek backup account via key_prompt -> op:key
        c = self.conn({"op": "add", "harness": "deepseek"}, CLAUDE_PROFILES="main",
                      AGENT_ACCOUNTS_EXTRA=extra_list, CLAUDE_LOGIN_KEYDIR=keydir)
        ev = c.recv()
        self.assertEqual(ev["event"], "key_prompt")
        self.assertEqual(ev["profile"], "deepseek-1")
        self.assertEqual(ev["harness"], "deepseek")
        secret_key = "sk-deepseek-SUPERSECRETKEY123"
        c.send({"op": "key", "key": secret_key})
        done = c.recv()
        self.assertEqual(done, {"event": "done", "loginExpiresAt": None, "restarted": 0, "busy": 0, "harness": "deepseek", "profile": "deepseek-1"})
        err = c.finish()
        self.assertNotIn(secret_key, err)
        self.assertEqual(open(os.path.join(keydir, "deepseek-1")).read().strip(), secret_key)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(keydir, "deepseek-1")).st_mode), 0o600)
        self.assertIn("deepseek-1:deepseek", open(extra_list).read())

        # Status now sees deepseek-1 as loggedIn=True
        c = self.conn({"op": "status"}, CLAUDE_PROFILES="main", AGENT_ACCOUNTS_EXTRA=extra_list, CLAUDE_LOGIN_KEYDIR=keydir)
        accts = {a["profile"]: a for a in c.recv()["accounts"]}
        self.assertEqual(accts["deepseek-1"], {"profile": "deepseek-1", "harness": "deepseek", "email": None, "loggedIn": True, "loginExpiresAt": None})
        c.finish()

        # 2. Add new Claude backup account (auto-picks alt3, no prior .claude.json needed)
        c = self.conn({"op": "add", "harness": "claude"}, CLAUDE_PROFILES="main alt alt2", AGENT_ACCOUNTS_EXTRA=extra_list)
        link = c.recv()
        self.assertEqual(link["event"], "link")
        self.assertEqual(link["profile"], "alt3")
        self.assertEqual(link["email"], "")
        c.send({"op": "code", "code": CODE})
        done = c.recv()
        self.assertEqual(done["event"], "done")
        self.assertEqual(done["profile"], "alt3")
        c.finish()
        self.assertIn("alt3:claude", open(extra_list).read())

        # 3. Add agy-3 when user does not exist and provision helper fails -> needs_provision
        c = self.conn({"op": "add", "harness": "agy", "profile": "agy-3"}, CLAUDE_PROFILES="main",
                      CLAUDE_LOGIN_AGY_USERS="agy-1", CLAUDE_LOGIN_AGY_PROVISION="/bin/false",
                      AGENT_ACCOUNTS_EXTRA=extra_list)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "needs_provision"})
        c.finish()


if __name__ == "__main__":
    unittest.main(verbosity=1)
