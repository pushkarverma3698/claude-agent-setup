#!/usr/bin/env python3
"""T-331: claude-notify drops a question the founder already answered, before sending. A stub tracker stands in for the real one.
No network, stdlib only. Usage: python3 routines/tests/test_notify_answered.py
"""
import json
import os
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NOTIFY = os.path.join(ROOT, "claude-notify")
STUB_OK = """#!/bin/bash
[ "$1 $2" = "answered --filter" ] || exit 2
out=""; held=""
while IFS= read -r l || [ -n "$l" ]; do
  case "$l" in
    *PROD_EC2_HOST*) held="Held by your choice, not asking again: T-4 2026-12-25: keep it on staging" ;;
    *) out="$out$l"$'\\n' ;;
  esac
done
printf '%s%s\\n' "$out" "$held"
"""
STUB_FAIL = "#!/bin/bash\necho 'tracker: no network' >&2\nexit 3\n"
ANSWERED = "access: add PROD_EC2_HOST and PROD_EC2_KEY so oplify-admin#71 can deploy"
OPEN = "access: add STRIPE_KEY to the billing repo"


class TestNotifyAnswered(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.mkdir(os.path.join(self.d, "log"))

    def stub(self, body):
        p = os.path.join(self.d, "tracker")
        open(p, "w").write(body)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        return p

    def send(self, text, tracker, kind="alert"):
        env = dict(os.environ, TRACKER_BIN=tracker, TELEGRAM_LOG_DIR=os.path.join(self.d, "log"),
                   CLAUDE_NOTIFY_ENV=os.path.join(self.d, "none.env"), CLAUDE_NOTIFY_REEXEC="1",
                   CLAUDE_NOTIFY_QUEUE=os.path.join(self.d, "q"), CLAUDE_NOTIFY_HOURS="00:00-23:59",
                   CLAUDE_NOTIFY_NOW="1767261600", CLAUDE_NOTIFY_SRC="test")
        r = subprocess.run(["bash", NOTIFY, "--kind", kind, "--urgent"], input=text, text=True, capture_output=True, env=env)
        recs = []
        for f in os.listdir(os.path.join(self.d, "log")):
            recs += [json.loads(x) for x in open(os.path.join(self.d, "log", f)) if x.strip()]
        return r, recs

    def test_01_answered_ask_is_dropped_and_open_ask_kept_word_for_word(self):
        r, recs = self.send(f"Report\n{ANSWERED}\n{OPEN}", self.stub(STUB_OK))
        self.assertEqual(len(recs), 1)
        self.assertIn(OPEN, recs[0]["text"])
        self.assertNotIn("PROD_EC2_KEY", recs[0]["text"])
        self.assertIn("Held by your choice", recs[0]["text"])

    def test_02_only_answered_asks_are_not_sent(self):
        r, recs = self.send(ANSWERED, self.stub(STUB_OK), kind="digest")
        self.assertEqual(r.stdout.strip(), "logged")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["sent"], 0)
        self.assertEqual(recs[0]["reason"], "answered")

    def test_03_a_failing_tracker_sends_the_text_unchanged(self):
        r, recs = self.send(f"{ANSWERED}\n{OPEN}", self.stub(STUB_FAIL))
        self.assertEqual(recs[0]["text"], f"{ANSWERED}\n{OPEN}")
        self.assertNotEqual(recs[0].get("reason"), "answered")
        self.assertIn("answered-filter skipped", r.stderr)

    def test_04_a_missing_tracker_sends_the_text_unchanged(self):
        r, recs = self.send(ANSWERED, os.path.join(self.d, "nope"))
        self.assertEqual(recs[0]["text"], ANSWERED)

    def test_06_no_filter_sends_the_text_as_given(self):
        env_tracker = self.stub(STUB_OK)
        env = dict(os.environ, TRACKER_BIN=env_tracker, TELEGRAM_LOG_DIR=os.path.join(self.d, "log"),
                   CLAUDE_NOTIFY_ENV=os.path.join(self.d, "none.env"), CLAUDE_NOTIFY_REEXEC="1", CLAUDE_NOTIFY_SRC="test")
        subprocess.run(["bash", NOTIFY, "--kind", "alert", "--urgent", "--no-filter"], input=ANSWERED, text=True, capture_output=True, env=env)
        recs = [json.loads(x) for f in os.listdir(os.path.join(self.d, "log")) for x in open(os.path.join(self.d, "log", f)) if x.strip()]
        self.assertEqual(recs[0]["text"], ANSWERED)

    def test_05_a_log_is_not_filtered(self):
        r, recs = self.send(ANSWERED, self.stub(STUB_OK), kind="log")
        self.assertEqual(recs[0]["text"], ANSWERED)


if __name__ == "__main__":
    unittest.main()
