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

# Keeps the rows in rows.json; unblock and park take the row out of Blocked, note leaves it; every call is logged.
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
        if r["task"] == a[3] and a[0] != "note": r["status"] = "Not started"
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

    def test_rule_5_omits_wait_default_only_for_cause_or_new_asks(self):
        q = "needs founder: Update the billing card on the account"
        # old ask without cause keeps its default button so cards already in his chat stay unchanged
        card, acts = db.make_card("p", row(blocker=q, default="Wait until updated", asked="2026-12-20T23:59Z"))
        self.assertEqual([b["key"] for b in card["buttons"]], ["default", "done"])
        self.assertIn("default", acts)
        # asked on or after 2026-12-21 without "?" and with NO_ACTION default: omit default, Done is there
        card, acts = db.make_card("p", row(blocker=q, default="Wait until updated", asked="2026-12-21T00:00Z"))
        self.assertEqual([b["key"] for b in card["buttons"]], ["done"])
        self.assertNotIn("default", acts)
        # row with a cause omits wait-default even when asked earlier
        card, acts = db.make_card("p", row(blocker=q, default="Keep waiting", asked="2026-12-19T10:00Z", cause="billing"))
        self.assertEqual([b["key"] for b in card["buttons"]], ["done"])
        self.assertNotIn("default", acts)
        # question with "?" keeps the wait default; non-wait default is kept too
        card, _ = db.make_card("p", row(blocker="needs founder: Should we pause billing?", default="Wait until Monday", asked="2026-12-21T00:00Z"))
        self.assertEqual([b["key"] for b in card["buttons"]], ["default"])
        card, _ = db.make_card("p", row(blocker=q, default="Use backup key", asked="2026-12-21T00:00Z"))
        self.assertEqual([b["key"] for b in card["buttons"]], ["default", "done"])

    def test_rows_without_cause_give_exact_old_card(self):
        r = row("T-25", blocker="needs founder: May I rename it now?", default="Keep the old name", reversible="no", asked="2026-12-01T09:00Z")
        card, acts = db.make_card("founderos-jobs", r)
        expected = {
            "id": db.card_id("founderos-jobs", r),
            "project": "founderos-jobs",
            "label": "Job hunt",
            "question": "May I rename it now?",
            "ifNothing": "If you do nothing: this task waits. Suggested: Keep the old name.",
            "buttons": [{"key": "yes", "label": "Yes"}, {"key": "default", "label": "Keep the old name"}],
        }
        self.assertEqual(card, expected)
        self.assertNotIn("urgent", card)
        self.assertEqual(acts, {"yes": ["unblock", "Yes"], "default": ["park", "Keep the old name"]})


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

    def test_a_question_back_is_saved_for_the_lead_and_the_task_keeps_waiting(self):
        """T-339, 2026-12-25: "Why do we need it?" put the task back in the queue as if he had agreed."""
        self.tap(self.first(), None, "Why do we need it?")
        self.run_bridge()
        w = self.writes()
        self.assertEqual((len(w), w[0][:4]), (1, ["note", "--project", "founderos-jobs", "T-25"]))
        self.assertTrue(w[0][4].endswith(": Why do we need it?"), w)
        self.assertEqual(w[0][5:], ["--label", "Founder asks"])
        self.assertIn("still waits", self.feed()["results"]["a1"]["text"])
        self.assertEqual(len(self.feed()["cards"]), 1)

    def test_not_needed_parks_with_his_words(self):
        self.tap(self.first(), None, "Not needed for now")
        self.run_bridge()
        self.assertEqual(self.writes()[0][0], "park")
        self.assertEqual(self.writes()[0][5:], ["--founder-said", "Not needed for now", "--source", "tg:a1"])
        self.assertIn("parked", self.feed()["results"]["a1"]["text"])

    def test_which_typed_replies_are_questions_or_declines(self):
        for want, texts in {
            "note": ["why", "Why do we need it", "What\u2019s this for", "explain", "How much?", "tell me more", "I don't understand", "yes but which card?"],
            "park": ["Not needed", "not needed anymore.", "Skip it", "later", "We don't need it", "not now", "leave it for now"],
            "unblock": ["No", "Yes", "Test it yourself. Authorised.", "Not needed on mobile, build the web part", "later this week, start with A",
                        "What I want is the blue one", "when it is ready, ship it", "skip the tests page, keep the rest"]}.items():
            for t in texts:
                self.assertEqual(db.typed(t), want, t)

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

    def set_projects(self, *names):
        with open(self.d + "/projects.json", "w") as f:
            json.dump([{"project": n} for n in names], f)

    def refresh(self):
        p = self.d + "/st/state.json"
        if os.path.exists(p):
            with open(p) as f:
                st = json.load(f)
            st["fed"] = 0
            with open(p, "w") as f:
                json.dump(st, f)
        self.assertEqual(self.run_bridge().returncode, 0)

    def test_three_rows_in_two_projects_become_one_card_and_id_stays_when_fourth_joins(self):
        self.set_projects("proj-a", "proj-b")
        r1 = row("T-1", blocker="needs founder: Update the billing card on the account", default="Wait until fixed", asked="2026-12-21T08:00Z", cause="billing")
        r2 = row("T-2", blocker="needs founder: PR #99 failed because of billing", default="Wait until fixed", asked="2026-12-21T07:00Z", cause="billing")  # un-cardable, still counted
        r3 = row("T-3", blocker="needs founder: Renew the billing plan", default="Wait until fixed", asked="2026-12-21T09:00Z", cause="billing")
        self.rows({"proj-a": [r1, r2], "proj-b": [r3]})
        self.assertEqual(self.run_bridge().returncode, 0)
        cards = self.feed()["cards"]
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c["question"], "Update the billing card on the account (3 tasks wait on this.)")
        self.assertTrue(c["urgent"])
        self.assertEqual([b["key"] for b in c["buttons"]], ["done"])
        cid = c["id"]
        # a fourth row joins later: card id stays the same, count updates to 4
        r4 = row("T-4", blocker="needs founder: Billing is still down", default="Wait until fixed", asked="2026-12-21T10:00Z", cause="billing")
        self.rows({"proj-a": [r1, r2], "proj-b": [r3, r4]})
        self.refresh()
        cards2 = self.feed()["cards"]
        self.assertEqual(len(cards2), 1)
        self.assertEqual(cards2[0]["id"], cid)
        self.assertEqual(cards2[0]["question"], "Update the billing card on the account (4 tasks wait on this.)")
        # when NO row of a cause can be a card, all of them are skipped
        self.rows({"proj-a": [r2], "proj-b": [row("T-5", blocker="needs founder: Check ~/tmp/log for billing", default="Wait", asked="2026-12-21T11:00Z", cause="billing")]})
        dry = subprocess.run([BRIDGE, "--once-dry"], env=self.env, capture_output=True, text=True)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertNotIn("CARD ", dry.stdout)
        self.assertIn("NONE proj-a T-2", dry.stdout)
        self.assertIn("NONE proj-b T-5", dry.stdout)

    def test_cause_card_always_has_done_and_unblocks_all_including_late_joiner(self):
        self.set_projects("proj-a", "proj-b")
        r1 = row("T-1", blocker="needs founder: Can you top up billing?", default="Wait until fixed", asked="2026-12-21T08:00Z", cause="billing")
        r2 = row("T-2", blocker="needs founder: PR #99 failed on billing", default="Wait until fixed", asked="2026-12-21T08:30Z", cause="billing")
        self.rows({"proj-a": [r1], "proj-b": [r2]})
        self.assertEqual(self.run_bridge().returncode, 0)
        card = self.feed()["cards"][0]
        self.assertIn("done", [b["key"] for b in card["buttons"]])
        cid = card["id"]
        # a third row joins AFTER the card was sent
        r3 = row("T-3", blocker="needs founder: Billing failed again", default="Wait until fixed", asked="2026-12-21T09:00Z", cause="billing")
        self.rows({"proj-a": [r1, r3], "proj-b": [r2]})
        self.tap(cid, "done", tap_id="u1")
        self.assertEqual(self.run_bridge().returncode, 0)
        writes = self.writes()
        self.assertEqual({(w[0], w[2], w[3]) for w in writes}, {("unblock", "proj-a", "T-1"), ("unblock", "proj-a", "T-3"), ("unblock", "proj-b", "T-2")})
        res = self.feed()["results"]["u1"]
        self.assertTrue(res["ok"])
        self.assertIn("3 tasks are back in the queue.", res["text"])
        self.assertEqual(self.feed()["cards"], [])

    def test_cause_card_single_row_park_and_typed_answer(self):
        self.set_projects("proj-a", "proj-b")
        # single row of a cause: no suffix, n=1 keeps today's wording
        r1 = row("T-1", blocker="needs founder: Fix the DNS record", default="Wait until fixed", asked="2026-12-21T08:00Z", cause="dns-setup")
        self.rows({"proj-a": [r1]})
        self.assertEqual(self.run_bridge().returncode, 0)
        c = self.feed()["cards"][0]
        self.assertEqual(c["question"], "Fix the DNS record")
        self.assertNotIn("urgent", c)
        self.tap(c["id"], "done", tap_id="s1")
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertIn("The task is back in the queue with your answer.", self.feed()["results"]["s1"]["text"])
        # typed answer: empty and secret refused, valid unblocks all rows of the cause
        a = row("T-2", blocker="needs founder: Fix the DNS record", default="Wait until fixed", asked="2026-12-21T09:00Z", cause="dns-setup")
        b = row("T-3", blocker="needs founder: DNS still missing", default="Wait until fixed", asked="2026-12-21T09:05Z", cause="dns-setup")
        self.rows({"proj-a": [a], "proj-b": [b]})
        self.refresh()
        cid2 = self.feed()["cards"][0]["id"]
        self.tap(cid2, None, "   ", tap_id="t1")
        self.tap(cid2, None, "key sk4abcdefgh1234567890abcdefgh", tap_id="t2")
        self.run_bridge()
        self.assertFalse(self.feed()["results"]["t1"]["ok"])
        self.assertFalse(self.feed()["results"]["t2"]["ok"])
        self.tap(cid2, None, "updated the record", tap_id="t3")
        self.run_bridge()
        self.assertTrue(self.feed()["results"]["t3"]["ok"])
        self.assertIn("2 tasks are back in the queue.", self.feed()["results"]["t3"]["text"])
        # park on multi-row cause card
        p1 = row("T-4", blocker="needs founder: Should we pause billing?", default="Keep it paused", asked="2026-12-21T10:00Z", cause="billing")
        p2 = row("T-5", blocker="needs founder: Should we pause billing?", default="Keep it paused", asked="2026-12-21T10:05Z", cause="billing")
        self.rows({"proj-a": [p1], "proj-b": [p2]})
        self.refresh()
        cid3 = self.feed()["cards"][0]["id"]
        self.tap(cid3, "default", tap_id="pk1")
        self.run_bridge()
        self.assertTrue(self.feed()["results"]["pk1"]["ok"])
        self.assertIn("2 tasks are parked; nothing is built.", self.feed()["results"]["pk1"]["text"])
        # no row left: "no longer waits" when not started, "Saved" when started after a crash
        self.tap(cid3, "done", tap_id="gone1")
        self.run_bridge()
        self.assertFalse(self.feed()["results"]["gone1"]["ok"])
        self.assertIn("no longer waits", self.feed()["results"]["gone1"]["text"])
        d1 = row("T-6", blocker="needs founder: Renew billing", default="Wait", asked="2026-12-21T11:00Z", cause="billing")
        self.rows({"proj-a": [d1]})
        self.refresh()
        cid4 = self.feed()["cards"][0]["id"]
        self.touch("die-after")
        self.tap(cid4, "done", tap_id="crash1")
        self.assertEqual(self.run_bridge().returncode, -9)
        os.remove(self.d + "/die-after")
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertTrue(self.feed()["results"]["crash1"]["ok"])
        self.assertTrue(self.feed()["results"]["crash1"]["text"].startswith("Saved:"))

    def test_a_question_or_decline_on_a_cause_card_touches_only_the_rows_that_ask_the_same(self):
        self.set_projects("proj-a", "proj-b")
        for text, verb in (("Why do we need it?", "note"), ("not needed", "park")):
            a = row("T-2", blocker="needs founder: Buy the domain", default="", asked="2026-12-21T09:05Z", cause="dns-setup")
            b = row("T-3", blocker="needs founder: Fix the DNS record", default="", asked="2026-12-21T09:00Z", cause="dns-setup")
            self.rows({"proj-a": [a], "proj-b": [b]})
            self.refresh()
            card = self.feed()["cards"][0]
            before = len(self.writes()) if os.path.exists(self.d + "/calls.log") else 0
            self.tap(card["id"], None, text, tap_id="q" + verb)
            self.run_bridge()
            new = [w for w in self.writes()[before:] if w[0] != "projects"]
            asked = "T-2" if card["question"].startswith("Buy") else "T-3"
            self.assertEqual([(w[0], w[3]) for w in new], [(verb, asked)])
            self.assertTrue(self.feed()["results"]["q" + verb]["ok"])

    def test_cause_tap_one_project_unreadable_retries_and_finishes_rest(self):
        self.set_projects("proj-a", "proj-b")
        r1 = row("T-1", blocker="needs founder: Push refused by remote", default="Wait", asked="2026-12-21T08:00Z", cause="github-push")
        r2 = row("T-2", blocker="needs founder: Push refused again", default="Wait", asked="2026-12-21T08:05Z", cause="github-push")
        r3 = row("T-3", blocker="needs founder: Remote rejected push", default="Wait", asked="2026-12-21T08:10Z", cause="github-push")
        self.rows({"proj-a": [r1, r2], "proj-b": [r3]})
        self.assertEqual(self.run_bridge().returncode, 0)
        cid = self.feed()["cards"][0]["id"]
        self.touch("fail-proj-b")
        self.tap(cid, "done", tap_id="r1")
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertNotIn("r1", self.feed().get("results", {}))
        self.assertEqual({(w[2], w[3]) for w in self.writes()}, {("proj-a", "T-1"), ("proj-a", "T-2")})
        os.remove(self.d + "/fail-proj-b")
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertTrue(self.feed()["results"]["r1"]["ok"])
        self.assertEqual([(w[2], w[3]) for w in self.writes()], [("proj-a", "T-1"), ("proj-a", "T-2"), ("proj-b", "T-3")])
        self.assertEqual(self.feed()["cards"], [])

    def test_cause_yes_answers_only_the_rows_that_ask_the_same(self):
        self.set_projects("proj-a", "proj-b")
        kw = dict(default="Keep it", cause="rename")
        self.rows({"proj-a": [row("T-1", blocker="needs founder: May I rename it?", asked="2026-12-21T08:00Z", **kw),
                              row("T-2", blocker="needs founder: May I rename it?", asked="2026-12-21T08:05Z", **kw)],
                   "proj-b": [row("T-3", blocker="needs founder: May I delete the old one?", asked="2026-12-21T08:10Z", **kw)]})
        self.assertEqual(self.run_bridge().returncode, 0)
        first = self.feed()["cards"][0]
        self.tap(first["id"], "yes", tap_id="y1")
        self.assertEqual(self.run_bridge().returncode, 0)
        self.assertEqual({(w[2], w[3]) for w in self.writes()}, {("proj-a", "T-1"), ("proj-a", "T-2")})
        left = self.feed()["cards"]
        self.assertEqual([c["question"] for c in left], ["May I delete the old one?"])
        self.assertNotEqual(left[0]["id"], first["id"])

    def test_cause_card_with_a_changed_question_is_a_new_card_and_the_old_tap_is_refused(self):
        self.set_projects("proj-a")
        r1 = row("T-1", blocker="needs founder: Pay the small bill.", default="", asked="2026-12-21T08:00Z", cause="billing")
        self.rows({"proj-a": [r1]})
        self.assertEqual(self.run_bridge().returncode, 0)
        old = self.feed()["cards"][0]["id"]
        self.rows({"proj-a": [{**r1, "blocker": "needs founder: Pay the large bill."}]})
        self.tap(old, "done", tap_id="c1")
        self.assertEqual(self.run_bridge().returncode, 0)
        res = self.feed()["results"]["c1"]
        self.assertFalse(res["ok"])
        self.assertIn("question changed", res["text"])
        self.assertEqual(self.writes(), [])
        self.assertNotEqual(self.feed()["cards"][0]["id"], old)

    def test_late_cause_tap_that_reached_some_rows_does_not_say_nothing_was_saved(self):
        self.set_projects("proj-a", "proj-b")
        kw = dict(blocker="needs founder: Pay the bill.", default="", cause="billing")
        self.rows({"proj-a": [row("T-1", asked="2026-12-21T08:00Z", **kw)], "proj-b": [row("T-2", asked="2026-12-21T08:05Z", **kw)]})
        self.assertEqual(self.run_bridge().returncode, 0)
        cid = self.feed()["cards"][0]["id"]
        self.touch("fail-proj-b")
        self.tap(cid, "done", tap_id="l1", age=31 * 60)
        self.assertEqual(self.run_bridge().returncode, 0)
        res = self.feed()["results"]["l1"]
        self.assertTrue(res["ok"])
        self.assertIn("Not every task list could be reached", res["text"])

    def test_urgent_order_and_promotion_card_has_urgent(self):
        self.set_projects("proj-a", "proj-b")
        self.worker_cards()
        self.rows({
            "proj-a": [
                row("T-1", blocker="needs founder: Old plain question?", default="Keep old", asked="2026-11-01T00:00Z"),
                row("T-2", blocker="needs founder: Ticking question?", default="Rank lower", reversible="yes", asked="2026-11-02T00:00Z"),
                row("T-3", blocker="needs founder: Fix DNS setup", default="Wait", asked="2026-11-03T00:00Z", cause="dns-setup"),
            ],
            "proj-b": [
                row("T-4", blocker="needs founder: Renew login token", default="Wait", asked="2026-12-21T09:00Z", cause="claude-login"),
            ],
        })
        self.assertEqual(self.run_bridge().returncode, 0)
        cards = self.feed()["cards"]
        self.assertEqual([c["question"] for c in cards], [
            PROMO["question"],
            "Renew login token",
            "Ticking question?",
            "Old plain question?",
            "Fix DNS setup",
        ])
        self.assertTrue(cards[0].get("urgent"))
        self.assertTrue(cards[1].get("urgent"))
        for c in cards[2:]:
            self.assertNotIn("urgent", c)


if __name__ == "__main__":
    unittest.main()
