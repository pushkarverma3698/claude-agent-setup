#!/usr/bin/env python3
"""agent-bot against a fake Telegram (in-process, and one local HTTP server) and a fake claude-login socket. No network.
Usage: python3 routines/tests/test_agent_bot.py"""
import importlib.machinery, importlib.util, json, os, socket, subprocess, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "agent-bot")
OWNER = 4242
CODE = "THECODE-1234567890abc#state-1234567890abc"
URL = "https://claude.ai/oauth/authorize?code=true&state=SECRETSTATE"
EMAIL = "someone@example.invalid"

os.environ["AGENT_BOT_HOURS"] = "0-24"
os.environ["NOTIFY_TZ"] = "UTC"
loader = importlib.machinery.SourceFileLoader("agent_bot", BIN)
spec = importlib.util.spec_from_loader("agent_bot", loader)
ab = importlib.util.module_from_spec(spec)
loader.exec_module(ab)


class FakeTg:
    def __init__(self):
        self.calls, self.mid, self.fail = [], 100, set()

    def call(self, method, _http_timeout=30, **p):
        self.calls.append((method, p))
        if method in self.fail:
            raise ab.TgError(400, "refused")
        if method == "sendMessage":
            self.mid += 1
            return {"message_id": self.mid}
        return True

    def sent(self):
        return [p["text"] for m, p in self.calls if m == "sendMessage"]

    def methods(self):
        return [m for m, _ in self.calls]


class FakeHelper:
    """claude-login on a unix socket: answers from a script keyed by the first request's op."""

    def __init__(self, path, accounts=None, link=None, codes=None):
        self.path, self.accounts = path, accounts or []
        self.link = link or {"event": "link", "url": URL, "email": EMAIL, "expiresInSec": 600}
        self.codes = list(codes or [{"event": "done", "loginExpiresAt": "2027-01-14T10:00:00Z", "restarted": 2, "busy": 0}])
        self.got = []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(c,), daemon=True).start()

    def one(self, c):
        f = c.makefile("rwb")
        def say(o):
            f.write((json.dumps(o) + "\n").encode()); f.flush()
        try:
            for line in f:
                req = json.loads(line)
                self.got.append(req)
                if req["op"] == "status":
                    say({"event": "status", "accounts": self.accounts}); break
                if req["op"] == "login":
                    say(self.link)
                    if self.link.get("event") != "link":
                        break
                if req["op"] == "code":
                    r = self.codes.pop(0)
                    say(r)
                    if r["event"] != "incomplete":
                        break
        finally:
            c.close()

    def close(self):
        self.srv.close()


def msg(text, uid=OWNER, chat=OWNER, ctype="private", mid=1, reply_to=None):
    m = {"message_id": mid, "from": {"id": uid}, "chat": {"id": chat, "type": ctype}, "text": text}
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to}
    return {"update_id": mid, "message": m}


def cb(data, uid=OWNER, chat=OWNER):
    return {"update_id": 9, "callback_query": {"id": "q1", "data": data, "from": {"id": uid}, "message": {"message_id": 7, "chat": {"id": chat, "type": "private"}}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        ab.SOCKET = os.path.join(self.tmp, "login.sock")
        ab.DECISIONS = os.path.join(self.tmp, "decisions")
        ab.LOG_DIR = os.path.join(self.tmp, "tglog")
        os.makedirs(ab.LOG_DIR)
        ab.RUNS = os.path.join(self.tmp, "no-runs")
        self.tg = FakeTg()
        self.bot = ab.Bot(self.tg, str(OWNER))
        self.helper = None

    def tearDown(self):
        if self.helper:
            self.helper.close()

    def wait(self):
        for t in self.bot.threads:
            t.join(10)

    def logged(self):
        p = os.path.join(ab.LOG_DIR, "agent-bot.jsonl")
        return open(p).read() if os.path.exists(p) else ""


class Pure(unittest.TestCase):
    def test_trusted_url(self):
        self.assertTrue(ab.is_trusted_url(URL))
        self.assertTrue(ab.is_trusted_url("https://console.anthropic.com/x"))
        for bad in ("http://claude.ai/x", "https://claude.ai.evil.test/x", "https://u:p@claude.ai/x", "https://claude.ai:8443/x", "nope"):
            self.assertFalse(ab.is_trusted_url(bad), bad)

    def test_code_shapes(self):
        self.assertTrue(ab.is_code_token(CODE))
        self.assertFalse(ab.is_code_token("/login main"))
        self.assertFalse(ab.is_code_token("https://claude.ai/abcdefghijklmnop"))
        self.assertTrue(ab.looks_like_code(CODE))
        self.assertFalse(ab.looks_like_code("hello there"))

    def test_done_text(self):
        self.assertEqual(ab.done_text({"loginExpiresAt": "2027-01-14T10:00:00Z", "restarted": 1, "busy": 2}),
                         "Signed in until 14 Jan. 1 phone session was restarted and use the new sign-in. 2 phone sessions are in use, "
                         "so I left them running. The nightly restart moves them to the new sign-in.")
        self.assertEqual(ab.done_text({"loginExpiresAt": None, "restarted": 0, "busy": 0}), "Signed in. No phone sessions were running.")

    def test_status_line_ended(self):
        self.assertIn("ended", ab.status_line({"profile": "main", "email": None, "loggedIn": True, "loginExpiresAt": "2020-01-01T00:00:00Z"}))
        self.assertIn("signed in until", ab.status_line({"profile": "alt", "email": "a@b.c", "loggedIn": True, "loginExpiresAt": "2999-01-01T00:00:00Z"}))

    def test_bad_feed_is_loud(self):
        with self.assertRaises(ValueError):
            ab.parse_feed(json.dumps({"generatedAt": 1, "cards": [{"id": "x"}], "readProjects": [], "results": {}}))
        with self.assertRaises(ValueError):
            ab.parse_feed("[]")

    def test_plan_caps_and_staleness(self):
        now = time.time()
        cards = [{"id": "%010x" % i, "project": "p", "label": "P", "question": "q?", "ifNothing": "x.", "buttons": [{"key": "a", "label": "A"}]} for i in range(7)]
        feed = {"generatedAt": now, "readProjects": ["p"], "cards": cards, "results": {}}
        self.assertEqual(len([a for a in ab.plan_cards(feed, {}, now) if a[0] == "send"]), ab.MAX_OPEN)
        self.assertEqual(ab.plan_cards(dict(feed, generatedAt=now - ab.FEED_STALE_S - 1), {}, now), [])
        # T-179: an urgent card goes out past the limit and takes no place in it
        urgent = dict(cards[6], id="f" * 10, urgent=True)
        sends = [a[1]["id"] for a in ab.plan_cards(dict(feed, cards=cards + [urgent]), {}, now) if a[0] == "send"]
        self.assertEqual((len(sends), urgent["id"] in sends), (ab.MAX_OPEN + 1, True))
        parsed = ab.parse_feed(json.dumps(dict(feed, cards=[urgent, cards[0]])))["cards"]
        self.assertEqual([c.get("urgent") for c in parsed], [True, None])
        state = {urgent["id"]: {"mid": 1, "card": urgent, "status": "open", "at": now}}
        self.assertEqual(len([a for a in ab.plan_cards(dict(feed, cards=[urgent] + cards), state, now) if a[0] == "send"]), ab.MAX_OPEN)


class Login(Base):
    def test_list_then_sign_in(self):
        self.helper = FakeHelper(ab.SOCKET, accounts=[{"profile": "main", "email": EMAIL, "loggedIn": False, "loginExpiresAt": None},
                                                      {"profile": "alt", "email": None, "loggedIn": True, "loginExpiresAt": "2999-01-01T00:00:00Z"}])
        self.bot.handle(msg("/login"))
        kb = self.tg.calls[-1][1]["reply_markup"]["inline_keyboard"]
        self.assertEqual([r[0]["callback_data"] for r in kb], ["cl:main", "cl:alt"])
        self.bot.handle(cb("cl:main"))
        last = self.tg.calls[-1][1]
        self.assertEqual(last["reply_markup"]["inline_keyboard"][0][0]["url"], URL)
        self.bot.handle(msg(CODE, mid=55))
        self.wait()
        self.assertIn(("deleteMessage", {"chat_id": OWNER, "message_id": 55}), self.tg.calls)
        self.assertIn("Signing in…", self.tg.sent())
        self.assertTrue(self.tg.sent()[-1].startswith("Signed in until 14 Jan. 2 phone sessions were restarted"), self.tg.sent()[-1])
        self.assertEqual(self.helper.got[-1], {"op": "code", "code": CODE})
        self.assertIsNone(self.bot.login)
        log = self.logged()
        for secret in (CODE, "SECRETSTATE", EMAIL):
            self.assertNotIn(secret, log)

    def test_incomplete_keeps_attempt_open(self):
        self.helper = FakeHelper(ab.SOCKET, codes=[{"event": "incomplete"}, {"event": "failed", "reason": "rejected"}])
        self.bot.handle(msg("/login alt"))
        self.bot.handle(msg("THECODE-1234567890abcdef", mid=2))
        self.wait()
        self.assertEqual(self.tg.sent()[-1], ab.INCOMPLETE)
        self.assertIsNotNone(self.bot.login)
        self.bot.handle(msg(CODE, mid=3))
        self.wait()
        self.assertEqual(self.tg.sent()[-1], ab.FAIL_TEXT["rejected"])
        self.assertIsNone(self.bot.login)

    def test_only_owner_private_chat(self):
        self.bot.handle(msg("/login", uid=999, chat=999))
        self.bot.handle(msg("/login", chat=-100, ctype="group"))
        self.assertEqual(self.tg.sent(), [ab.REFUSED, ab.REFUSED])
        self.bot.handle(cb("cl:main", uid=999))
        self.assertEqual(self.tg.calls[-1][0], "answerCallbackQuery")
        self.assertNotIn("Starting", self.tg.calls[-1][1]["text"])

    def test_stray_code_is_deleted(self):
        self.bot.handle(msg(CODE, mid=77))
        self.assertIn(("deleteMessage", {"chat_id": OWNER, "message_id": 77}), self.tg.calls)
        self.assertEqual(self.tg.sent(), [ab.OVER])

    def test_delete_refused_is_said(self):
        self.tg.fail.add("deleteMessage")
        self.bot.handle(msg(CODE, mid=78))
        self.assertIn(ab.DELETE_FAILED, self.tg.sent()[-1])

    def test_untrusted_link_refused(self):
        self.helper = FakeHelper(ab.SOCKET, link={"event": "link", "url": "https://evil.test/x", "email": EMAIL, "expiresInSec": 600})
        self.bot.handle(msg("/login main"))
        self.assertEqual(self.tg.sent(), [ab.FAIL_TEXT["unavailable"]])
        self.assertIsNone(self.bot.login)

    def test_unknown_profile(self):
        self.helper = FakeHelper(ab.SOCKET, link={"event": "failed", "reason": "bad_request"})
        self.bot.handle(msg("/login nosuch"))
        self.bot.handle(msg("/login ../etc"))
        self.assertEqual(self.tg.sent(), [ab.UNKNOWN_PROFILE, ab.UNKNOWN_PROFILE])

    def test_no_helper(self):
        self.bot.handle(msg("/login"))
        self.assertEqual(self.tg.sent(), [ab.FAIL_TEXT["not_answering"]])

    def test_status(self):
        self.helper = FakeHelper(ab.SOCKET, accounts=[{"profile": "main", "email": None, "loggedIn": False, "loginExpiresAt": None}])
        runs = os.path.join(self.tmp, "runs")
        open(runs, "w").write("#!/bin/sh\necho 'bh-morning  ok  2h ago <x>'\n")
        os.chmod(runs, 0o755)
        ab.RUNS = runs
        self.bot.handle(msg("/status"))
        t = self.tg.sent()[-1]
        self.assertIn("<b>main</b>: ended", t)
        self.assertIn("bh-morning  ok  2h ago &lt;x&gt;", t)


class Cards(Base):
    def setUp(self):
        super().setUp()
        os.makedirs(ab.DECISIONS)
        self.card = {"id": "abcdef0123", "project": "p", "label": "Shop", "question": "Ship the sale banner?", "ifNothing": "It ships Friday.",
                     "buttons": [{"key": "yes", "label": "Ship it"}, {"key": "no", "label": "Hold"}]}
        self.feed({})

    def feed(self, results, cards=None):
        with open(os.path.join(ab.DECISIONS, "feed.json"), "w") as f:
            json.dump({"generatedAt": int(time.time() * 1000), "readProjects": ["p"], "cards": [self.card] if cards is None else cards,
                       "results": results}, f)

    def taps(self):
        p = os.path.join(ab.DECISIONS, "taps.jsonl")
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []

    def cards(self):
        return json.load(open(os.path.join(ab.DECISIONS, "cards.json")))

    def test_send_tap_result(self):
        self.bot.sync_cards()
        self.assertEqual([r[0]["callback_data"] for r in self.tg.calls[-1][1]["reply_markup"]["inline_keyboard"]],
                         ["dq:abcdef0123:yes", "dq:abcdef0123:no", "dq:abcdef0123:later"])
        st = self.cards()["abcdef0123"]
        self.assertEqual(st["status"], "open")
        self.assertGreater(st["at"], 10 ** 12, "at is epoch ms, as the FounderOS bot writes it")
        self.bot.sync_cards()
        self.assertEqual(self.tg.methods().count("sendMessage"), 1, "an open card is not sent twice")
        self.bot.handle(cb("dq:abcdef0123:yes"))
        self.assertEqual(self.tg.calls[-1][1]["text"], "Saving.")
        tap = self.taps()[0]
        self.assertEqual((tap["cardId"], tap["key"], tap["note"]), ("abcdef0123", "yes", None))
        self.bot.handle(cb("dq:abcdef0123:no"))
        self.assertEqual(self.tg.calls[-1][1]["text"], "Already answered.")
        self.feed({tap["tapId"]: {"ok": True, "text": "Saved: Ship it."}}, cards=[])
        self.bot.sync_cards()
        self.assertEqual(self.cards()["abcdef0123"]["status"], "closed")
        self.assertIn("Saved: Ship it.", self.tg.calls[-1][1]["text"])

    def test_typed_reply_and_later(self):
        self.bot.sync_cards()
        mid = self.cards()["abcdef0123"]["mid"]
        self.bot.handle(msg("x" * 501, reply_to=mid, mid=5))
        self.assertIn("too long", self.tg.sent()[-1])
        self.bot.handle(cb("dq:abcdef0123:later"))
        self.assertEqual(self.cards()["abcdef0123"]["status"], "later")
        self.bot.handle(msg("Ship it next week", reply_to=mid, mid=6))
        self.assertEqual(self.taps()[-1]["note"], "Ship it next week")
        self.assertIsNone(self.taps()[-1]["key"])

    def test_no_folder_no_cards(self):
        os.remove(os.path.join(ab.DECISIONS, "feed.json"))
        os.rmdir(ab.DECISIONS)
        self.bot.sync_cards()
        self.assertEqual(self.tg.calls, [])
        self.bot.handle(cb("dq:abcdef0123:yes"))
        self.assertEqual(self.tg.calls[-1][1]["text"], "That button is out of date.")

    def test_heartbeat_touched_on_loop_pass(self):
        """T-206: every loop pass touches DECISIONS_DIR/bot-alive (at least every 5 min), even with no feed or no cards."""
        self.assertLessEqual(ab.POLL_S, 300)
        alive = os.path.join(ab.DECISIONS, "bot-alive")
        self.assertFalse(os.path.exists(alive))
        os.remove(os.path.join(ab.DECISIONS, "feed.json"))
        orig_call = self.tg.call
        self.tg.call = lambda method, _http_timeout=30, **p: [] if method == "getUpdates" else orig_call(method, _http_timeout, **p)
        self.assertEqual(self.bot.run(once=True), 0)
        self.assertTrue(os.path.exists(alive))
        old = time.time() - 600
        os.utime(alive, (old, old))
        self.feed({}, cards=[])
        self.assertEqual(self.bot.run(once=True), 0)
        self.assertGreater(os.path.getmtime(alive), old + 500)
        self.assertEqual(self.tg.methods(), [])

    def test_agy_login_helpers(self):
        self.assertTrue(ab.is_trusted_url("https://accounts.google.com/o/oauth2/auth?client_id=1"))
        self.assertFalse(ab.is_trusted_url("https://accounts.google.com/ServiceLogin"))
        self.assertTrue(ab.is_code_token("https://antigravity.google/oauth-callback?code=4/0Abc12345", "agy"))
        self.assertFalse(ab.is_code_token("https://antigravity.google/oauth-callback?code=4/0Abc12345", "claude"))
        self.assertIn("[agy]", ab.status_line({"profile": "agy-2", "harness": "agy", "email": None, "loggedIn": False, "loginExpiresAt": None}))
        self.assertEqual(ab.done_text({"harness": "agy", "loginExpiresAt": None, "restarted": 0, "busy": 0}), "Signed in.")
        self.assertIn("verification", ab.FAIL_TEXT["verification_required"].lower())
        self.assertIn("already", ab.FAIL_TEXT["already_exists"].lower())
        self.assertIn("agent-agy-provision", ab.FAIL_TEXT["needs_provision"])

    def test_account_command_shows_provider_buttons(self):
        self.bot.handle(msg("/account", mid=40))
        self.assertIn("backup account", self.tg.sent()[-1])
        kb = json.dumps(self.tg.calls[-1][1].get("reply_markup", {}))
        for h in ("claude", "agy", "deepseek"):
            self.assertIn("ac:" + h, kb)


class FakeApi(BaseHTTPRequestHandler):
    updates, got, status = [], [], 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        method = self.path.rsplit("/", 1)[-1]
        FakeApi.got.append((self.path, method, body))
        if FakeApi.status != 200:
            out = {"ok": False, "error_code": FakeApi.status, "description": "Conflict"}
        elif method == "getUpdates":
            out = {"ok": True, "result": [u for u in FakeApi.updates if u["update_id"] >= body.get("offset", 0)]}
        else:
            out = {"ok": True, "result": {"message_id": 1}}
        data = json.dumps(out).encode()
        self.send_response(FakeApi.status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Process(unittest.TestCase):
    """The real script, as systemd runs it, against a local HTTP Telegram."""

    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        FakeApi.got, FakeApi.status = [], 200
        FakeApi.updates = [msg("/help", mid=11)]
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, TELEGRAM_BOT_TOKEN="123:SECRETTOKEN", TELEGRAM_CHAT_ID=str(OWNER),
                        AGENT_BOT_API="http://127.0.0.1:%d" % self.srv.server_port, DECISIONS_DIR=os.path.join(self.tmp, "none"),
                        TELEGRAM_LOG_DIR=self.tmp, CLAUDE_LOGIN_SOCKET=os.path.join(self.tmp, "none.sock"))

    def tearDown(self):
        self.srv.shutdown()

    def run_bot(self, env):
        return subprocess.run([sys.executable, BIN, "--once"], env=env, capture_output=True, text=True, timeout=60)

    def test_once_answers_and_confirms(self):
        r = self.run_bot(self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        methods = [m for _, m, _ in FakeApi.got]
        self.assertEqual(methods, ["getUpdates", "sendMessage", "getUpdates"])
        self.assertIn("/login", FakeApi.got[1][2]["text"])
        self.assertEqual(FakeApi.got[2][2]["offset"], 12)
        self.assertNotIn("SECRETTOKEN", r.stderr)

    def test_conflict_is_named(self):
        FakeApi.status = 409
        r = self.run_bot(self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("conflict", r.stderr)
        self.assertNotIn("SECRETTOKEN", r.stderr)

    def test_missing_config(self):
        r = self.run_bot(dict(self.env, TELEGRAM_CHAT_ID="-1001"))
        self.assertEqual(r.returncode, 78)
        self.assertIn("not a group id", r.stderr)


if __name__ == "__main__":
    unittest.main()
