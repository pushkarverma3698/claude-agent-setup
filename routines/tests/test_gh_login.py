#!/usr/bin/env python3
"""gh-login and gh-push-probe against a fake gh and a fake git (push only) on PATH, over a socketpair. No network, no real account.
fixtures/gh-2.105-auth-login-web.txt is what the real gh 2.105.0 printed on the VPS for `gh auth login --web` with no
terminal (2026-12-16), the code replaced by WXYZ-9876. Usage: python3 routines/tests/test_gh_login.py"""
import json, os, shutil, signal, socket, stat, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "bin", "gh-login")
PROBE = os.path.join(HERE, "..", "bin", "gh-push-probe")
FIXTURE = os.path.join(HERE, "fixtures", "gh-2.105-auth-login-web.txt")
CODE = "WXYZ-9876"
TOKEN = "gho_SECRETTOKENVALUE"
OLD = "gho_OLDTOKENVALUE"
LOGIN = "pushkarverma3698"

FAKE_GH = r'''#!%(py)s
import os, subprocess, sys, time
root = os.environ["FAKE_ROOT"]
d = os.environ["GH_CONFIG_DIR"]
hosts = os.path.join(d, "hosts.yml")
def log(name, s):
    open(os.path.join(root, name), "a").write(s + "\n")
def token():
    try:
        for l in open(hosts):
            if "oauth_token:" in l: return l.split(":", 1)[1].strip()
    except OSError:
        pass
    return None
a = sys.argv[1:]
log("gh.log", " ".join(a) + " env=" + ",".join(k for k in ("GH_TOKEN", "GITHUB_TOKEN") if k in os.environ)
    + " browser=" + os.environ.get("BROWSER", "") + " live=" + str(d == os.environ["FAKE_LIVE"]))
if a[:2] == ["auth", "login"]:
    open(os.path.join(root, "login.pid"), "w").write(str(os.getpid()))
    gc = subprocess.Popen(["sleep", "300"])
    open(os.path.join(root, "grandchild.pid"), "w").write(str(gc.pid))
    sys.stderr.write(open(os.environ["FAKE_FIXTURE"]).read()); sys.stderr.flush()
    mode = os.environ.get("FAKE_MODE", "ok")
    if mode == "hang":
        time.sleep(300)
    time.sleep(0.3)
    if mode == "denied":
        sys.stderr.write("failed to authenticate via web browser: The authorization request was denied.\n"); sys.exit(1)
    if mode == "expired":
        sys.stderr.write("failed to authenticate via web browser: The device code has expired.\n"); sys.exit(1)
    open(hosts, "w").write("github.com:\n    oauth_token: %(token)s\n    user: %%s\n" %% os.environ.get("FAKE_LOGIN", "%(login)s"))
    sys.stderr.write("✓ Authentication complete.\n✓ Logged in as x\n"); sys.exit(0)
if a[:2] == ["auth", "token"]:
    t = token()
    if t: print(t); sys.exit(0)
    sys.exit(1)
if a[:2] == ["auth", "status"]:
    t = token()
    if not t or (os.environ.get("FAKE_BREAK_LIVE") and t == "%(token)s" and d == os.environ["FAKE_LIVE"]):
        print("X Failed to log in to github.com"); sys.exit(1)
    sys.exit(0)
if a[:2] == ["api", "user"]:
    t = token()
    if not t or t == "dead": print("HTTP 401: Bad credentials"); sys.exit(1)
    for l in open(hosts):
        if l.strip().startswith("user:"): print(l.split(":", 1)[1].strip()); sys.exit(0)
    sys.exit(1)
if a[:2] == ["auth", "setup-git"]:
    sys.exit(0)
sys.exit(2)
'''

FAKE_GIT = r'''#!%(py)s
import os, sys
a = sys.argv[1:]
if "push" not in a:
    os.execv(os.environ["FAKE_REAL_GIT"], [os.environ["FAKE_REAL_GIT"]] + a)
open(os.path.join(os.environ["FAKE_ROOT"], "push.log"), "a").write(" ".join(a) + " env=" +
    ",".join(k for k in ("GH_TOKEN", "GITHUB_TOKEN") if k in os.environ) + " cfg=" + os.environ.get("GH_CONFIG_DIR", "") + "\n")
mode = os.environ.get("FAKE_PUSH", "ok")
url = "https://github.com/pushkarverma3698/founderos-tracker.git/"
if mode == "ok":
    print("To " + url + "\n*\tHEAD:refs/heads/zz-push-probe\t[new branch]\nDone"); sys.exit(0)
if mode == "email":
    sys.stderr.write("remote: You must verify your email address.\nremote: See https://github.com/settings/emails.\n"
                     "fatal: unable to access '%%s': The requested URL returned error: 403\n" %% url); sys.exit(128)
if mode == "denied":
    sys.stderr.write("remote: Permission to pushkarverma3698/founderos-tracker.git denied to someone.\n"
                     "fatal: unable to access '%%s': The requested URL returned error: 403\n" %% url); sys.exit(128)
if mode == "hang":
    import time; time.sleep(60)
if mode == "noauth":
    sys.stderr.write("fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"); sys.exit(128)
sys.stderr.write("fatal: unable to access '%%s': Could not resolve host: github.com\n" %% url); sys.exit(128)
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
    def __init__(self, env, first=None):
        self.sock, theirs = socket.socketpair()
        self.proc = subprocess.Popen([sys.executable, BIN], stdin=theirs, stdout=theirs, stderr=subprocess.PIPE, env=env)
        theirs.close()
        self.buf = b""
        if first is not None:
            self.sock.sendall(first if isinstance(first, bytes) else json.dumps(first).encode() + b"\n")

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
        self.root = r = tempfile.mkdtemp(prefix="ghl-test-")
        self.addCleanup(shutil.rmtree, r, True)
        self.home = os.path.join(r, "home"); os.makedirs(self.home)
        self.live = os.path.join(self.home, ".config", "gh")
        os.makedirs(os.path.join(r, "tmp")); os.makedirs(os.path.join(r, "bin"))
        for name, body in (("gh", FAKE_GH), ("git", FAKE_GIT)):
            p = os.path.join(r, "bin", name)
            with open(p, "w") as f:
                f.write(body % {"py": sys.executable, "token": TOKEN, "login": LOGIN})
            os.chmod(p, 0o755)
        self.env = {"PATH": os.path.join(r, "bin") + os.pathsep + os.environ["PATH"], "FAKE_ROOT": r,
                    "FAKE_REAL_GIT": shutil.which("git"), "FAKE_FIXTURE": FIXTURE, "FAKE_LIVE": self.live,
                    "TMPDIR": os.path.join(r, "tmp"), "GH_LOGIN_HOME": self.home, "GH_LOGIN_LOCKDIR": os.path.join(r, "locks"),
                    "GH_LOGIN_TIMEOUT": "30", "GH_TOKEN": "env-token-must-not-be-used", "GITHUB_TOKEN": "env-token-2"}
        self.conns = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for c in self.conns:
            if c.proc.poll() is None:
                c.proc.kill(); c.proc.wait()
        for f in ("login.pid", "grandchild.pid"):
            try:
                os.kill(int(self.read(f)[0]), signal.SIGKILL)
            except (OSError, ValueError, IndexError):
                pass

    def read(self, name):
        try:
            with open(os.path.join(self.root, name)) as f:
                return f.read().split()
        except OSError:
            return []

    def text(self, name):
        try:
            with open(os.path.join(self.root, name)) as f:
                return f.read()
        except OSError:
            return ""

    @staticmethod
    def rb(path):
        with open(path, "rb") as f:
            return f.read()

    def hosts(self, token=OLD, user=LOGIN):
        os.makedirs(self.live, exist_ok=True)
        path = os.path.join(self.live, "hosts.yml")
        with open(path, "w") as f:
            f.write("github.com:\n    oauth_token: %s\n    user: %s\n" % (token, user))
        os.chmod(path, 0o600)
        return path

    def conn(self, first, **env):
        c = Conn(dict(self.env, **env), first)
        self.conns.append(c)
        return c

    def assert_clean(self, err):
        for secret in (CODE, "WXYZ", TOKEN, OLD, "SECRET", "env-token", "@", "github.com/login"):
            self.assertNotIn(secret, err)

    def assert_no_leftovers(self):
        self.assertEqual(os.listdir(os.path.join(self.root, "tmp")), [])
        for f in ("login.pid", "grandchild.pid"):
            if os.path.exists(os.path.join(self.root, f)):
                self.assertTrue(gone(int(self.read(f)[0])), f + " still alive")

    def to_code(self, c):
        ev = c.recv()
        self.assertEqual(ev["event"], "code", ev)
        return ev

    def assert_env_scrubbed(self):
        for line in self.text("gh.log").splitlines() + self.text("push.log").splitlines():
            self.assertIn("env= ", line + " ", line)   # neither GH_TOKEN nor GITHUB_TOKEN reached gh or git

    # ---- status
    def status(self, **env):
        c = self.conn({"op": "status"}, **env)
        ev = c.recv()
        self.assertIsNone(c.recv())
        self.assert_clean(c.finish())
        return ev

    def test_status_ok(self):
        self.hosts()
        self.assertEqual(self.status(), {"event": "status", "accounts": [
            {"account": "claude-agent", "login": LOGIN, "tokenOk": True, "push": "ok"}]})
        push = self.text("push.log")
        self.assertIn("push --dry-run", push)
        self.assertIn("HEAD:refs/heads/zz-push-probe", push)
        self.assertIn("cfg=" + self.live, push)
        self.assert_env_scrubbed()
        self.assertEqual(os.listdir(os.path.join(self.root, "tmp")), [])

    def test_status_email_unverified(self):
        self.hosts()
        acc = self.status(FAKE_PUSH="email")["accounts"][0]
        self.assertEqual((acc["login"], acc["tokenOk"], acc["push"]), (LOGIN, True, "email_unverified"))

    def test_status_denied(self):
        self.hosts()
        self.assertEqual(self.status(FAKE_PUSH="denied")["accounts"][0]["push"], "denied")

    def test_status_dead_token(self):
        self.hosts(token="dead")
        acc = self.status(FAKE_PUSH="denied")["accounts"][0]
        self.assertEqual((acc["login"], acc["tokenOk"], acc["push"]), (None, False, "denied"))

    def test_status_no_token(self):
        acc = self.status()["accounts"][0]
        self.assertEqual(acc, {"account": "claude-agent", "login": None, "tokenOk": False, "push": "no_token"})
        self.assertEqual(self.text("push.log"), "")   # no probe without a token

    def test_status_helper_without_credentials_and_network_error(self):
        self.hosts()
        self.assertEqual(self.status(FAKE_PUSH="noauth")["accounts"][0]["push"], "no_token")
        self.assertEqual(self.status(FAKE_PUSH="dns")["accounts"][0]["push"], "error")

    def probe(self, **env):
        """gh-push-probe run directly, as claude-auth-check and the routines do."""
        e = dict(self.env, GH_CONFIG_DIR=self.live, **env)
        del e["GH_TOKEN"], e["GITHUB_TOKEN"]
        t = time.time()
        r = subprocess.run([PROBE], env=e, capture_output=True, text=True, timeout=60)
        self.assert_clean(r.stderr + r.stdout)
        return r.stdout, r.returncode, time.time() - t

    def test_push_probe_contract(self):
        self.hosts()
        for mode, word in (("ok", "ok"), ("email", "email_unverified"), ("denied", "denied"), ("noauth", "no_token"),
                           ("dns", "error")):
            out, rc, _ = self.probe(FAKE_PUSH=mode)
            self.assertEqual((out, rc), (word + "\n", 0 if word == "ok" else 2), mode)
        self.assertEqual(self.text("push.log").count("push --dry-run --no-verify --porcelain"), 5)
        self.assertEqual(os.listdir(os.path.join(self.root, "tmp")), [])

    def test_push_probe_without_token_asks_nothing(self):
        self.assertEqual(self.probe()[:2], ("no_token\n", 2))
        self.assertEqual(self.text("push.log"), "")

    def test_push_probe_hard_time_limit(self):
        self.hosts()
        out, rc, took = self.probe(FAKE_PUSH="hang", GH_PUSH_PROBE_TIMEOUT="2")
        self.assertEqual((out, rc), ("error\n", 2))
        self.assertLess(took, 6)
        self.assertEqual(os.listdir(os.path.join(self.root, "tmp")), [])

    # ---- login
    def test_happy_path(self):
        path = self.hosts()
        c = self.conn({"op": "login"})
        ev = self.to_code(c)
        self.assertEqual(ev["userCode"], CODE)
        self.assertEqual(ev["url"], "https://github.com/login/device")
        self.assertTrue(0 < ev["expiresInSec"] <= 30)
        self.assertEqual(c.recv(), {"event": "done", "login": LOGIN, "push": "ok"})
        self.assertIsNone(c.recv())
        err = c.finish()
        self.assert_clean(err)
        self.assertIn("gh-login: claude-agent done push=ok", err)
        self.assertIn(TOKEN.encode(), self.rb(path))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        log = self.text("gh.log")
        self.assertIn("auth login --hostname github.com --git-protocol https --web --scopes workflow", log)
        self.assertIn("browser=true live=False", [l for l in log.splitlines() if l.startswith("auth login")][0])
        self.assertIn("auth setup-git", log)
        self.assert_env_scrubbed()
        self.assert_no_leftovers()

    def test_signed_out_account_gets_a_new_file(self):
        c = self.conn({"op": "login"})
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "done", "login": LOGIN, "push": "ok"})
        c.finish()
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.live, "hosts.yml")).st_mode), 0o600)

    def test_done_reports_unverified_email(self):
        self.hosts()
        c = self.conn({"op": "login"}, FAKE_PUSH="email")
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "done", "login": LOGIN, "push": "email_unverified"})
        self.assert_clean(c.finish())

    def test_wrong_account_leaves_live_file_identical(self):
        path = self.hosts()
        before = self.rb(path)
        c = self.conn({"op": "login"}, FAKE_LOGIN="someone-else")
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "wrong_account"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assertNotIn("setup-git", self.text("gh.log"))
        self.assert_no_leftovers()

    def test_not_saved_restores_the_old_file(self):
        path = self.hosts()
        before = self.rb(path)
        c = self.conn({"op": "login"}, FAKE_BREAK_LIVE="1")
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "not_saved"})
        self.assert_clean(c.finish())
        self.assertEqual(self.rb(path), before)
        self.assertEqual([f for f in os.listdir(self.live)], ["hosts.yml"])   # no .new- sibling left
        self.assert_no_leftovers()

    def test_not_saved_without_an_old_file_leaves_none(self):
        c = self.conn({"op": "login"}, FAKE_BREAK_LIVE="1")
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "not_saved"})
        c.finish()
        self.assertFalse(os.path.exists(os.path.join(self.live, "hosts.yml")))

    def test_denied_and_expired_on_github(self):
        for mode in ("denied", "expired"):
            path = self.hosts()
            before = self.rb(path)
            c = self.conn({"op": "login"}, FAKE_MODE=mode)
            self.to_code(c)
            self.assertEqual(c.recv(), {"event": "failed", "reason": mode})
            self.assert_clean(c.finish())
            self.assertEqual(self.rb(path), before)
            self.assert_no_leftovers()

    def test_own_time_limit_is_expired(self):
        self.hosts()
        c = self.conn({"op": "login"}, FAKE_MODE="hang", GH_LOGIN_TIMEOUT="2")
        self.to_code(c)
        self.assertEqual(c.recv(), {"event": "failed", "reason": "expired"})
        self.assert_clean(c.finish())
        self.assert_no_leftovers()

    def test_client_disconnect_kills_child_and_removes_temp(self):
        self.hosts()
        c = self.conn({"op": "login"}, FAKE_MODE="hang")
        self.to_code(c)
        self.assertTrue(os.listdir(os.path.join(self.root, "tmp")))
        err = c.finish()
        self.assertIn("cancelled", err)
        self.assert_clean(err)
        self.assert_no_leftovers()

    def test_sigterm_kills_child_and_removes_temp(self):
        self.hosts()
        c = self.conn({"op": "login"}, FAKE_MODE="hang")
        self.to_code(c)
        c.proc.send_signal(signal.SIGTERM)
        c.proc.wait(timeout=10)
        self.assert_clean(c.finish())
        self.assert_no_leftovers()

    def test_second_attempt_is_busy(self):
        self.hosts()
        a = self.conn({"op": "login"}, FAKE_MODE="hang")
        self.to_code(a)
        b = self.conn({"op": "login"})
        self.assertEqual(b.recv(), {"event": "failed", "reason": "busy"})
        self.assert_clean(b.finish())
        a.finish()
        self.assert_no_leftovers()

    def test_gh_gives_no_code(self):
        c = self.conn({"op": "login"}, GH_LOGIN_GH="/usr/bin/false")
        self.assertEqual(c.recv(), {"event": "failed", "reason": "unavailable"})
        c.finish()
        self.assert_no_leftovers()

    def test_bad_requests(self):
        for raw in (json.dumps({"op": "nope"}).encode() + b"\n", b"{not json\n", b"[1]\n", b"\n",
                    b"x" * 9000 + b"\n", b"x" * 9000):
            c = self.conn(raw)
            self.assertEqual(c.recv(), {"event": "failed", "reason": "bad_request"}, raw[:30])
            self.assert_clean(c.finish())
        self.assertFalse(os.path.exists(os.path.join(self.root, "login.pid")))


if __name__ == "__main__":
    unittest.main(verbosity=1)
