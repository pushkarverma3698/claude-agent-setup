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
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            for r in recs:
                fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def write_cards(self, cards):
        path = os.path.join(self.dir, "decisions", "cards.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(cards if isinstance(cards, str) else json.dumps(cards))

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

    def _card(self, cid="265f", project="acme-api", label="Server", question="Which disk?",
              buttons=None, at=None, sent_at=None):
        entry = {
            "mid": 16353,
            "status": "closed",
            "at": at if at is not None else int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000) - 60000,
            "card": {
                "id": cid,
                "project": project,
                "label": label,
                "question": question,
                "ifNothing": "Wait",
                "buttons": buttons if buttons is not None else [{"key": "default", "label": "Use the default"}],
            },
        }
        if sent_at is not None:
            entry["sentAt"] = sent_at
        return entry

    def test_12_tap_with_card_missing_card_missing_button_and_note(self):
        self.write_cards({
            "265f": self._card("265f"),
            "3333": self._card("3333", project="", label="Queue", question="Retry?", buttons=[{"key": "yes", "label": "Yes"}]),
        })
        self.write("decisions/taps.jsonl", [
            {"tapId": "t1", "cardId": "265f", "key": "default", "note": None, "ts": ago(30)},
            {"tapId": "t2", "cardId": "9999", "key": "skip", "note": None, "ts": ago(25)},
            {"tapId": "t3", "cardId": "3333", "key": "custom", "note": None, "ts": ago(20)},
            {"tapId": "t4", "cardId": "265f", "key": "default", "note": "check tomorrow", "ts": ago(15)},
        ])
        recs = self.records()
        got = [(r["who"], r["src"], r["chat"], r["sent"], r["repo"], r["text"], "waited_s" in r) for r in recs]
        self.assertEqual(got, [
            ("user", "tap", "dm", True, "acme-api", "Use the default on Server: Which disk?", False),
            ("user", "tap", "dm", True, "", "skip on card 9999", False),
            ("user", "tap", "dm", True, "", "custom on Queue: Retry?", False),
            ("user", "tap", "dm", True, "acme-api", "Use the default on Server: Which disk? · note: check tomorrow", False),
        ])
        out = self.run_tool().stdout
        self.assertIn("FOUNDER  tap | acme-api | dm\n    Use the default on Server: Which disk?", out)
        self.assertNotIn("waited ", out)

    def test_13_no_decisions_folder_and_broken_files_warn_and_keep_going(self):
        # No decisions folder: normal run still prints other records cleanly.
        self.write("notify-claude-agent.jsonl", [notify(10, "still here")])
        r = self.run_tool()
        self.assertEqual([x["text"] for x in json.loads(self.run_tool("--json").stdout)["records"]], ["still here"])
        self.assertEqual(r.stderr, "")

        # Broken last line in taps.jsonl: valid tap still printed.
        self.write_cards({"265f": self._card("265f")})
        self.write("decisions/taps.jsonl", [
            {"tapId": "t1", "cardId": "265f", "key": "default", "note": None, "ts": ago(5)},
            '{"tapId":"t2","cardId":"26',
        ])
        self.assertEqual([x["text"] for x in self.records("--src", "tap")], ["Use the default on Server: Which disk?"])

        # Broken cards.json: warns on stderr and still prints everything else.
        self.write_cards('{"265f": {"mid": 1')
        r = self.run_tool()
        self.assertIn("cannot read", r.stderr)
        self.assertIn("still here", r.stdout)
        self.assertIn("default on card 265f", r.stdout)

    def test_14_sent_at_sets_waited_s_and_header_and_ignores_at(self):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        ts = lambda mins: (now - dt.timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ms = lambda dt_obj: int(dt_obj.timestamp() * 1000)

        t_short = now - dt.timedelta(minutes=40)
        t_mid = now - dt.timedelta(minutes=30)
        t_long = now - dt.timedelta(minutes=20)
        t_future = now - dt.timedelta(minutes=10)
        t_no_sent = now - dt.timedelta(minutes=5)

        self.write_cards({
            "c1": self._card("c1", label="Short", sent_at=ms(t_short - dt.timedelta(minutes=12))),
            "c2": self._card("c2", label="Mid", sent_at=ms(t_mid - dt.timedelta(hours=2, minutes=5))),
            "c3": self._card("c3", label="Long", sent_at=ms(t_long - dt.timedelta(days=1, hours=3, minutes=20))),
            "c4": self._card("c4", label="Future", sent_at=ms(t_future + dt.timedelta(minutes=5))),
            "c5": self._card("c5", label="OnlyAt", at=ms(t_no_sent - dt.timedelta(hours=4))),
        })
        self.write("decisions/taps.jsonl", [
            {"tapId": "w1", "cardId": "c1", "key": "default", "note": None, "ts": ts(40)},
            {"tapId": "w2", "cardId": "c2", "key": "default", "note": None, "ts": ts(30)},
            {"tapId": "w3", "cardId": "c3", "key": "default", "note": None, "ts": ts(20)},
            {"tapId": "w4", "cardId": "c4", "key": "default", "note": None, "ts": ts(10)},
            {"tapId": "w5", "cardId": "c5", "key": "default", "note": None, "ts": ts(5)},
        ])
        recs = self.records("--src", "tap")
        self.assertEqual([r.get("waited_s") for r in recs], [12 * 60, (2 * 60 + 5) * 60, (27 * 60 + 20) * 60, None, None])
        self.assertNotIn("waited_s", recs[3])
        self.assertNotIn("waited_s", recs[4])
        out = self.run_tool().stdout
        self.assertIn("| waited 12 min\n", out)
        self.assertIn("| waited 2 h 5 min\n", out)
        self.assertIn("| waited 1 d 3 h\n", out)
        lines = out.splitlines()
        for i, line in enumerate(lines):
            if "Future" in line or "OnlyAt" in line:
                self.assertNotIn("waited ", lines[i - 1])

    def test_15_duplicate_tap_id_deduped_and_distinct_taps_not_collapsed(self):
        self.write_cards({"265f": self._card("265f")})
        self.write("decisions/taps.jsonl", [
            {"tapId": "dup1", "cardId": "265f", "key": "default", "note": None, "ts": ago(30)},
            {"tapId": "dup1", "cardId": "265f", "key": "default", "note": None, "ts": ago(29)},
            {"tapId": "uniq2", "cardId": "265f", "key": "default", "note": None, "ts": ago(20)},
        ])
        recs = self.records()
        self.assertEqual(len(recs), 2)
        self.assertEqual([r["count"] for r in recs], [1, 1])
        self.assertEqual(json.loads(self.run_tool("--json").stdout)["total"], 2)

    def test_16_who_user_since_grep_and_cursor_include_taps(self):
        self.write_cards({"265f": self._card("265f")})
        self.write("notify-claude-agent.jsonl", [notify(15, "agent note")])
        self.write("founderos.jsonl", [{"ts": ago(12), "chat": "42", "src": "user", "text": "typed reply", "mid": 5}])
        self.write("decisions/taps.jsonl", [
            {"tapId": "old", "cardId": "265f", "key": "default", "note": None, "ts": ago(60 * 30)},
            {"tapId": "new", "cardId": "265f", "key": "default", "note": None, "ts": ago(10)},
        ])
        self.assertEqual([r["text"] for r in self.records("--who", "user")],
                         ["typed reply", "Use the default on Server: Which disk?"])
        self.assertEqual([r["src"] for r in self.records("--who", "user", "--since", "24h")], ["user", "tap"])
        self.assertEqual([r["src"] for r in self.records("--who", "user", "--since", "7d")], ["tap", "user", "tap"])
        self.assertEqual([r["src"] for r in self.records("--grep", "which disk")], ["tap"])
        self.run_tool("--advance", "triage", "--to", ago(11))
        self.assertEqual([r["src"] for r in self.records("--cursor", "triage")], ["tap"])


if __name__ == "__main__":
    unittest.main()
