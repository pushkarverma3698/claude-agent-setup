#!/usr/bin/env python3
"""Tests for routines/bin/telegram-log. Run: python3 routines/ready/test_telegram_log.py  (no network)."""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "bin", "telegram-log")


def ago(minutes):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def notify(minutes, text, src="session", cwd="/home/claude-agent/work/wt/acme-jobs", **kw):
    return {"ts": ago(minutes), "src": src, "user": "claude-agent", "session": "s1", "cwd": cwd, "repo": "FounderOS",
            "branch": "beta", "html": False, "buttons": [], "text": text, "parts": 1, "sent": 1, **kw}


class TelegramLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "log")
        os.makedirs(self.dir)
        self.env = {**os.environ, "TELEGRAM_LOG_DIR": self.dir, "TELEGRAM_LOG_CURSOR_DIR": os.path.join(self.tmp.name, "cur"),
                    "NOTIFY_TZ": "UTC", "NOTIFY_TZ_LABEL": "UTC"}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, recs):
        with open(os.path.join(self.dir, name), "a", encoding="utf-8") as fh:
            for r in recs:
                fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def run_tool(self, *args):
        r = subprocess.run([sys.executable, TOOL, *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def records(self, *args):
        return json.loads(self.run_tool("--json", *args).stdout)["records"]

    def test_01_merges_senders_in_time_order_and_reads_the_rotation(self):
        self.write("notify-claude-agent.jsonl.1", [notify(50, "old part")])
        self.write("notify-claude-agent.jsonl", [notify(10, "routine report", src="routine:acme-jobs")])
        self.write("founderos.jsonl", [{"ts": ago(30), "chat": "42", "src": "jobs-feed", "text": "<b>3 new jobs</b> &amp; more", "mid": 7},
                                       {"ts": ago(20), "chat": "42", "src": "user", "text": "the apply button <is> broken", "mid": 8}])
        got = [(r["who"], r["src"], r["text"]) for r in self.records()]
        self.assertEqual(got, [("agent", "session", "old part"), ("bot", "jobs-feed", "3 new jobs & more"),
                               ("user", "user", "the apply button <is> broken"), ("agent", "routine:acme-jobs", "routine report")])

    def test_02_founderos_edit_replaces_text_and_delete_drops_it(self):
        self.write("founderos.jsonl", [{"ts": ago(30), "chat": "42", "src": "bot", "text": "draft 1", "mid": 1},
                                       {"ts": ago(29), "chat": "42", "src": "bot", "text": "draft 1 final", "mid": 1},
                                       {"ts": ago(28), "chat": "42", "src": "bot", "text": "gone soon", "mid": 2},
                                       {"ts": ago(27), "chat": "42", "src": "bot", "mid": 2, "del": True},
                                       {"ts": ago(26), "chat": "99", "src": "bot", "text": "other chat, same mid", "mid": 1}])
        got = [(r["text"], bool(r.get("edited"))) for r in self.records()]
        self.assertEqual(got, [("draft 1 final", True), ("other chat, same mid", False)])

    def test_03_routine_and_task_come_from_the_worktree_or_the_src(self):
        self.write("notify-claude-agent.jsonl", [notify(5, "a", cwd="/home/claude-agent/work/wt/acme-jobs-t-123-fix-x"),
                                                 notify(4, "b", cwd="/tmp", src="runner:web-client"),
                                                 notify(3, "c", cwd="/tmp", src="routine-sweep")])
        got = [(r["routine"], r["task"]) for r in self.records()]
        self.assertEqual(got, [("acme-jobs", "t-123-fix-x"), ("web-client", ""), ("", "")])

    def test_04_repeats_collapse_with_count_even_when_times_differ(self):
        self.write("notify-root.jsonl", [notify(30, "sweep: web-client dead at 07:10", src="routine-sweep", cwd="/"),
                                         notify(20, "sweep: web-client dead at 08:10", src="routine-sweep", cwd="/"),
                                         notify(10, "sweep: acme dead at 09:10", src="routine-sweep", cwd="/")])
        recs = self.records()
        self.assertEqual([r["count"] for r in recs], [2, 1])
        out = self.run_tool().stdout
        self.assertIn("3 messages", out)
        self.assertIn("×2, last", out)

    def test_05_digest_shows_where_html_stripped_undelivered_and_cut_long_text(self):
        self.write("notify-claude-agent.jsonl", [
            notify(9, "<b>Report</b>\n\n\n\nline &lt;2&gt;", html=True, buttons=[["Open PR", "https://x.test/1"]], src="routine:acme-run",
                   cwd="/home/claude-agent/work/wt/acme-run", repo="acme-api", branch="feat/t5-x"),
            notify(8, "lost one", sent=0, error="Bad Request: chat not found"),
            notify(7, "z" * 3000)])
        out = self.run_tool().stdout
        self.assertIn("agent  routine:acme-run | acme-run · acme-api@feat/t5-x", out)
        self.assertIn("    Report\n\n    line <2>\n    [buttons: Open PR]", out)
        self.assertIn("NOT DELIVERED: Bad Request: chat not found", out)
        self.assertIn("… [500 more chars: --max-chars 0 shows all]", out)
        self.assertNotIn("z" * 2501, out)
        self.assertIn("z" * 3000, self.run_tool("--max-chars", "0").stdout)

    def test_06_cursor_reads_from_where_advance_left_it(self):
        self.write("notify-claude-agent.jsonl", [notify(60 * 30, "too old for 24h"), notify(60, "seen before"), notify(5, "new")])
        self.assertEqual([r["text"] for r in self.records("--cursor", "triage")], ["seen before", "new"])  # no cursor yet: 24h
        self.run_tool("--advance", "triage", "--to", ago(30))
        self.assertEqual([r["text"] for r in self.records("--cursor", "triage")], ["new"])
        out = self.run_tool("--cursor", "triage").stdout
        self.assertIn("telegram-log --advance triage --to ", out)
        self.assertEqual([r["text"] for r in self.records("--since", "7d")], ["too old for 24h", "seen before", "new"])

    def test_07_filters_and_skip_routine(self):
        self.write("notify-claude-agent.jsonl", [notify(9, "triage report", cwd="/home/claude-agent/work/wt/telegram-triage"),
                                                 notify(8, "Needs you: merge PR 12"), notify(7, "all quiet", src="routine-verdict")])
        self.assertEqual([r["text"] for r in self.records("--skip-routine", "telegram-triage")], ["Needs you: merge PR 12", "all quiet"])
        self.assertEqual([r["text"] for r in self.records("--grep", "needs YOU")], ["Needs you: merge PR 12"])
        self.assertEqual([r["text"] for r in self.records("--src", "verdict")], ["all quiet"])
        self.assertEqual([r["text"] for r in self.records("--who", "user")], [])

    def test_08_bad_lines_are_skipped_and_a_missing_folder_is_said(self):
        self.write("notify-claude-agent.jsonl", ["not json", json.dumps({"no": "ts"}), json.dumps(notify(3, "ok"))])
        self.assertEqual([r["text"] for r in self.records()], ["ok"])
        self.env["TELEGRAM_LOG_DIR"] = os.path.join(self.tmp.name, "nope")
        r = self.run_tool()
        self.assertIn("No messages in this window.", r.stdout)
        self.assertIn("no log folder", r.stderr)

    def test_09_bad_since_and_advance_without_to_fail_loudly(self):
        r = subprocess.run([sys.executable, TOOL, "--since", "yesterday"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        r = subprocess.run([sys.executable, TOOL, "--advance", "triage"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--to", r.stderr)

    def test_10_agent_bot_lines_carry_their_own_repo(self):
        self.write("agent-bot.jsonl", [{"ts": ago(5), "chat": "42", "src": "agent-bot", "repo": "agent-bot", "text": "<b>Shop</b> card", "mid": 3},
                                       {"ts": ago(4), "chat": "42", "src": "user", "text": "/status", "mid": 4}])
        got = [(r["who"], r["repo"], r["text"]) for r in self.records()]
        self.assertEqual(got, [("bot", "agent-bot", "Shop card"), ("user", "", "/status")])

    def test_11_kind_shown_filtered_and_log_not_listed_as_failed(self):
        self.write("notify-claude-agent.jsonl", [
            notify(12, "quiet entry", kind="log", sent=0, parts=0),
            notify(11, "wake alert", kind="alert", sent=1),
            notify(10, "daily summary", kind="digest", sent=1),
            notify(9, "failed alert", kind="alert", sent=0, error="Bad Request"),
            notify(8, "legacy no kind", sent=1),
        ])
        out = self.run_tool().stdout
        self.assertIn("| log\n    quiet entry", out)
        self.assertNotIn("NOT DELIVERED\n    quiet entry", out)
        # quiet entry header must not say NOT DELIVERED, while failed alert still does
        for line in out.splitlines():
            if "quiet entry" in line:
                self.assertNotIn("NOT DELIVERED", line)
        quiet_hdr = [l for l in out.splitlines() if l.endswith("| log")]
        self.assertEqual(len(quiet_hdr), 1)
        self.assertNotIn("NOT DELIVERED", quiet_hdr[0])
        self.assertIn("| alert | NOT DELIVERED: Bad Request", out)
        self.assertIn("| digest", out)
        self.assertIn("legacy no kind", out)
        # JSON: log counts as sent=False, kind preserved
        recs = self.records()
        by_text = {r["text"]: r for r in recs}
        self.assertFalse(by_text["quiet entry"]["sent"])
        self.assertEqual(by_text["quiet entry"]["kind"], "log")
        self.assertEqual(by_text["legacy no kind"]["kind"], "")
        # --kind filter
        self.assertEqual([r["text"] for r in self.records("--kind", "alert")], ["wake alert", "failed alert"])
        self.assertEqual([r["text"] for r in self.records("--kind", "digest")], ["daily summary"])
        self.assertEqual([r["text"] for r in self.records("--kind", "log")], ["quiet entry"])


if __name__ == "__main__":
    unittest.main()
