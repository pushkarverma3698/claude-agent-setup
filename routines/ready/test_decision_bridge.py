#!/usr/bin/env python3
"""Tests for decision-bridge: which questions become cards, and that a tap is applied once, for the same question only."""
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.join(HERE, "..", "bin", "decision-bridge")
loader = importlib.machinery.SourceFileLoader("decision_bridge", BRIDGE)
db = importlib.util.module_from_spec(importlib.util.spec_from_loader("decision_bridge", loader))
loader.exec_module(db)

# Keeps the rows in rows.json; unblock and park take the row out of Blocked; every call is logged.
FAKE_TRACKER = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]; a = sys.argv[1:]
if a[0] == "projects":
    print(open(d + "/projects.json").read() if os.path.exists(d + "/projects.json") else "[]"); sys.exit(0)
rows = json.load(open(d + "/rows.json")); project = a[a.index("--project") + 1]
open(d + "/calls.log", "a").write(json.dumps(a) + "\\n")
if os.path.exists(d + "/fail-" + a[0]) or os.path.exists(d + "/fail-" + project): sys.exit(1)
if a[0] == "list": print(json.dumps(rows.get(project, [])))
else:
    for r in rows[project]:
        if r["task"] == a[3]: r["status"] = "Not started"
    json.dump(rows, open(d + "/rows.json", "w"))
    if os.path.exists(d + "/die-after"): os.kill(os.getppid(), 9)
"""


# decision-worker: logs each tap; answers from worker-answer, or exits 75 (GitHub down) when it is missing.
FAKE_WORKER = """#!/bin/bash
echo "$*" >>"$FAKE_DIR/worker.log"
[ -f "$FAKE_DIR/worker-answer" ] || exit 75
cat "$FAKE_DIR/worker-answer"
"""
PROMO = {"id": "abcdef0123", "project": "promote", "label": "Promotion: acme/api", "question": "Promote acme/api to production? PR #7",
         "ifNothing": "If you do nothing: it stays unmerged.", "buttons": [{"key": "go", "label": "Promote to prod"}, {"key": "hold", "label": "Hold"}]}


def row(task="T-25", blocker="needs founder: May I rename it now?", default="Keep the old name", reversible="no", **kw):
    return {"task": task, "status": "Blocked", "title": "x", "blocker": blocker, "default": default, "reversible": reversible, "asked": "", **kw}


class Pure(unittest.TestCase):
    def test_the_same_question_asked_again_is_a_new_card(self):
        """T-177 review: the bot never re-sends a card he answered, and block sends no text, so a repeated ask needs its own id."""
        first, again = row(asked="2026-12-21T09:00Z"), row(asked="2026-12-22T09:00Z")
        self.assertNotEqual(db.card_id("p", first), db.card_id("p", again))
        self.assertEqual(db.card_id("p", first), db.card_id("p", dict(first)))
        # an ask from before the change keeps the id of the card already in his chat
        self.assertEqual(db.card_id("p", row(asked="2026-12-01T09:00Z")), db.card_id("p", row()))

    def test_plain_question_passes_and_code_words_do_not(self):
        self.assertEqual(db.why_no_card("May I rename it now?", "Keep the old name"), "")
        for q in ("Is PR #12 fine?", "Shall T-39 go?", "Is app#27 ok?", "May I edit bh_ready?", "See ~/x/y ok?", "May I change jobs.csv?", "Is BR-PAY-05 right?"):
            self.assertIn("not plain", db.why_no_card(q, ""), q)
        self.assertIn("not plain", db.why_no_card("May I?", "Merge PR 5"))
        self.assertIn("too long", db.why_no_card("a " * 200 + "?", ""))
        self.assertEqual(db.why_no_card("Put the AWS key on the server", ""), "")   # T-177: a thing to do is a card (Done button)

    def test_every_card_has_a_button_that_settles_it(self):
        """T-177, 2026-12-16: 11 of 12 asks had no card; a do-this ask had no question mark and no button."""
        card, acts = db.make_card("p", row(blocker="needs founder: Put the AWS key on the server", default=""))
        self.assertEqual([b["key"] for b in card["buttons"]], ["done"])
        self.assertEqual(acts["done"][0], "unblock")
        card, acts = db.make_card("p", row(blocker="needs founder: Which outcome metric should planning aim at?", default="", **{"class": "access"}))
        self.assertEqual([b["key"] for b in card["buttons"]], ["decide"])
        self.assertIn("You decide", acts["decide"][1])
        for cls in ("money", "send", "irreversible", "personal"):
            card, _ = db.make_card("p", row(blocker="needs founder: Which plan should we buy?", default="", **{"class": cls}))
            self.assertEqual(card["buttons"], [], cls)   # only he settles these: a typed reply or Not now

    def test_tracker_refuses_what_a_card_cannot_show(self):
        loader = importlib.machinery.SourceFileLoader("tracker_mod", os.path.join(HERE, "..", "bin", "tracker"))
        tr = importlib.util.module_from_spec(importlib.util.spec_from_loader("tracker_mod", loader))
        loader.exec_module(tr)
        self.assertEqual([p.pattern for p in tr.CARD_PLAIN], [p.pattern for p in db.PLAIN])
        self.assertEqual(tr.CARD_MAX, db.MAX_QUESTION)
        for q in ("May I rename it now?", "Put the AWS key on the server", "Is PR #12 fine?", "a " * 200, "See ~/x/y ok?"):
            self.assertEqual(bool(tr.card_problem(q, "")), bool(db.why_no_card(" ".join(q.split()), "")), q)

    def test_yes_only_when_yes_is_the_whole_answer(self):
        self.assertTrue(db.yes_fits("May I rename it now? Links may change."))
        for q in ("May I use A or B?", "May I set it up? If yes, say the most it may cost.", "Which one?", "Will you buy it?"):
            self.assertFalse(db.yes_fits(q), q)

    def test_a_do_nothing_default_parks_and_another_one_queues(self):
        self.assertEqual(db.make_card("p", row())[1]["default"], ["park", "Keep the old name"])
        self.assertEqual(db.make_card("p", row(default="Rank them lower"))[1]["default"], ["unblock", "Rank them lower"])
        self.assertEqual(db.make_card("p", row(default="Notify me first"))[1]["default"][0], "unblock")

    def test_only_rows_that_wait_for_him(self):
        self.assertIsNone(db.question_of(row(blocker="waits on Google: x?")))
        self.assertIsNone(db.question_of(row(status="Parked")))

    def test_the_note_leaves_out_a_question_that_would_block_the_row_again(self):
        self.assertIn("rename", db.note_for("May I rename it?", "Yes"))
        self.assertNotIn("open question", db.note_for("Is this an open question?", "Yes"))


class Run(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        d = self.d = self.t.name
        self.shared = d + "/decisions"
        with open(d + "/tracker", "w") as f:
            f.write(FAKE_TRACKER)
        os.chmod(d + "/tracker", 0o755)
        self.rows({"founderos-jobs": [row()]})
        self.env = {**os.environ, "FAKE_DIR": d, "TRACKER_BIN": d + "/tracker", "DECISIONS_DIR": self.shared, "DECISION_BRIDGE_STATE": d + "/st/state.json",
                    "DECISION_WORKER_CARDS": d + "/worker-cards.json", "DECISION_WORKER_BIN": d + "/worker"}
        with open(d + "/worker", "w") as f:
            f.write(FAKE_WORKER)
        os.chmod(d + "/worker", 0o755)

    def tearDown(self):
        self.t.cleanup()

    def rows(self, r):
        with open(self.d + "/rows.json", "w") as f:
            json.dump(r, f)

    def run_bridge(self):
        return subprocess.run([BRIDGE], env=self.env, capture_output=True, text=True)

    def feed(self):
        with open(self.shared + "/feed.json") as f:
            return json.load(f)

    def tap(self, card, key="yes", note=None, tap_id="a1", age=0):
        ts = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat().replace("+00:00", "Z")
        with open(self.shared + "/taps.jsonl", "a") as f:
            f.write(json.dumps({"tapId": tap_id, "cardId": card, "key": key, "note": note, "ts": ts}) + "\n")

    def writes(self):
        with open(self.d + "/calls.log") as f:
            return [c for c in map(json.loads, f) if c[0] != "list"]

    def first(self):
        self.assertEqual(self.run_bridge().returncode, 0)
        return self.feed()["cards"][0]["id"]

    def touch(self, name):
        open(os.path.join(self.d, name), "w").close()

    def test_feed_and_folder(self):
        self.first()
        self.assertEqual(stat.S_IMODE(os.stat(self.shared).st_mode), 0o2770)
        self.assertEqual(stat.S_IMODE(os.stat(self.shared + "/feed.json").st_mode), 0o640)
        self.assertEqual([b["key"] for b in self.feed()["cards"][0]["buttons"]], ["yes", "default"])

    def test_a_project_missing_from_the_labels_still_gets_its_cards(self):
        """T-177: tracker block sends no text for a founder ask, so a project the bridge does not read would reach him by no route."""
        with open(self.d + "/projects.json", "w") as f:  # what `tracker projects --json` finds in every conf dir
            json.dump([{"project": "founderos-jobs"}, {"project": "new-proj"}], f)
        self.rows({"founderos-jobs": [row()], "new-proj": [row("T-7")]})
        r = self.run_bridge()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = {(c["project"], c["label"]) for c in self.feed()["cards"]}
        self.assertEqual(got, {("founderos-jobs", "Job hunt"), ("new-proj", "new-proj")})

    def test_yes_unblocks_once_with_the_question_in_the_note(self):
        cid = self.first()
        self.tap(cid)
        self.run_bridge()
        self.run_bridge()
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][:4], ["unblock", "--project", "founderos-jobs", "T-25"])
        self.assertIn('asked "May I rename it now?": Yes', self.writes()[0][4])
        self.assertTrue(self.feed()["results"]["a1"]["ok"])
        self.assertEqual(self.feed()["cards"], [])

    def test_do_nothing_default_parks(self):
        self.tap(self.first(), "default")
        self.run_bridge()
        self.assertEqual(self.writes()[0][0], "park")

    def test_typed_answer(self):
        self.tap(self.first(), None, "--call it\njobhunt; $(rm -rf x)")
        self.run_bridge()
        self.assertTrue(self.writes()[0][4].endswith(": --call it jobhunt; $(rm -rf x)"))

    def test_a_typed_key_is_never_saved(self):
        self.tap(self.first(), None, "here sk4abcdefgh1234567890abcdefgh")
        self.run_bridge()
        self.assertEqual(self.writes(), [])
        self.assertIn("never send", self.feed()["results"]["a1"]["text"].lower())

    def test_changed_question_is_refused(self):
        cid = self.first()
        self.rows({"founderos-jobs": [row(blocker="needs founder: May I delete it now?")]})
        self.tap(cid)
        self.run_bridge()
        self.assertEqual(self.writes(), [])
        self.assertFalse(self.feed()["results"]["a1"]["ok"])

    def test_no_longer_blocked_unknown_card_unknown_key_and_old_tap_are_refused(self):
        cid = self.first()
        self.tap("ffffffffff", tap_id="b1")
        self.tap(cid, "zzz", tap_id="b2")
        self.tap(cid, tap_id="b3", age=db.TAP_MAX_AGE + 60)
        self.run_bridge()
        self.rows({"founderos-jobs": [row(status="Done")]})
        self.tap(cid, tap_id="b4")
        self.run_bridge()
        self.assertEqual(self.writes(), [])
        self.assertEqual([r["ok"] for r in self.feed()["results"].values()], [False] * 4)

    def test_tracker_down_is_retried_then_reported(self):
        cid = self.first()
        self.touch("fail-unblock")
        self.tap(cid)
        self.run_bridge()
        self.assertNotIn("a1", self.feed()["results"])
        os.remove(self.d + "/fail-unblock")
        self.run_bridge()
        self.assertTrue(self.feed()["results"]["a1"]["ok"])

    def test_tracker_down_for_too_long(self):
        cid = self.first()
        self.touch("fail-unblock")
        self.tap(cid, age=db.GIVE_UP + 60)
        self.run_bridge()
        self.assertFalse(self.feed()["results"]["a1"]["ok"])

    def test_a_crash_after_the_tracker_call_is_reported_as_saved_and_not_repeated(self):
        cid = self.first()
        self.touch("die-after")
        self.tap(cid)
        self.assertEqual(self.run_bridge().returncode, -9)
        os.remove(self.d + "/die-after")
        self.run_bridge()
        self.assertEqual(len(self.writes()), 1)
        self.assertTrue(self.feed()["results"]["a1"]["ok"])

    def test_a_project_that_cannot_be_read_is_left_out_of_readProjects(self):
        self.touch("fail-founderos-jobs")
        self.run_bridge()
        self.assertEqual(self.feed()["cards"], [])
        self.assertNotIn("founderos-jobs", self.feed()["readProjects"])
        self.assertIn("agent-setup", self.feed()["readProjects"])

    def test_half_written_and_bad_lines(self):
        cid = self.first()
        with open(self.shared + "/taps.jsonl", "w") as f:
            f.write('nonsense\n"text"\n')
        self.tap(cid)
        with open(self.shared + "/taps.jsonl", "a") as f:
            f.write('{"tapId": "c')
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertEqual(len(self.writes()), 1)

    def test_quick_question_first(self):
        self.rows({"founderos-jobs": [row("T-1", asked="2026-11-01T00:00Z"), row("T-2", default="Rank lower", reversible="yes", asked="2026-11-30T00:00Z"), row("T-3")]})
        self.run_bridge()
        self.assertEqual([c["ifNothing"][:30] for c in self.feed()["cards"]][0], "If you do nothing: “Rank lower")

    def worker_cards(self, cards=(PROMO,), read=True, age=0):
        with open(self.d + "/worker-cards.json", "w") as f:
            json.dump({"generatedAt": int((time.time() - age) * 1000), "read": read, "cards": list(cards)}, f)

    def worker_log(self):
        try:
            with open(self.d + "/worker.log") as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def test_promotion_card_goes_first_and_its_project_counts_as_read(self):
        self.worker_cards()
        self.run_bridge()
        feed = self.feed()
        self.assertEqual(feed["cards"][0]["id"], "abcdef0123")
        self.assertEqual(len(feed["cards"]), 2)
        self.assertIn("promote", feed["readProjects"])

    def test_stale_or_unread_worker_cards(self):
        self.worker_cards(age=3600)
        self.run_bridge()
        self.assertEqual([c["id"] for c in self.feed()["cards"] if c["project"] == "promote"], [])
        self.assertNotIn("promote", self.feed()["readProjects"])
        self.worker_cards(read=False)
        os.utime(self.d + "/worker-cards.json", (time.time() + 5, time.time() + 5))
        self.run_bridge()
        self.assertNotIn("promote", self.feed()["readProjects"])
        self.assertEqual(self.feed()["cards"][0]["id"], "abcdef0123")

    def test_new_worker_cards_refresh_the_feed_at_once(self):
        self.run_bridge()
        self.worker_cards()
        os.utime(self.d + "/worker-cards.json", (time.time() + 5, time.time() + 5))
        self.run_bridge()
        self.assertEqual(self.feed()["cards"][0]["id"], "abcdef0123")

    def test_promotion_tap_runs_the_worker_once_and_shows_its_answer(self):
        self.worker_cards()
        self.run_bridge()
        with open(self.d + "/worker-answer", "w") as f:
            f.write('{"ok":true,"text":"Merged acme/api promotion #7."}\n')
        self.tap("abcdef0123", "go", tap_id="p1")
        self.run_bridge()
        self.run_bridge()
        self.assertEqual(self.worker_log(), ["tap p1 abcdef0123 go"])
        self.assertEqual(self.feed()["results"]["p1"], {"ok": True, "text": "Merged acme/api promotion #7."})
        self.assertEqual(self.writes(), [])

    def test_promotion_tap_retried_while_github_is_down_then_reported(self):
        self.worker_cards()
        self.run_bridge()
        self.tap("abcdef0123", "go", tap_id="p2")
        self.run_bridge()
        self.assertNotIn("p2", self.feed().get("results", {}))
        self.tap("abcdef0123", "go", tap_id="p3", age=3600)
        self.run_bridge()
        self.assertFalse(self.feed()["results"]["p3"]["ok"])
        self.assertEqual(len(self.worker_log()), 3)

    def test_typed_answer_or_unknown_key_on_a_promotion_card_runs_nothing(self):
        self.worker_cards()
        self.run_bridge()
        self.tap("abcdef0123", None, "yes merge it", tap_id="p4")
        self.tap("abcdef0123", "yes", tap_id="p5")
        self.run_bridge()
        self.assertEqual(self.worker_log(), [])
        self.assertFalse(self.feed()["results"]["p4"]["ok"])
        self.assertFalse(self.feed()["results"]["p5"]["ok"])


if __name__ == "__main__":
    unittest.main()
