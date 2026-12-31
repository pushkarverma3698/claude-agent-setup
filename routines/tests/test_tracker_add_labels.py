#!/usr/bin/env python3
"""Tests for T-338: `tracker add --notes` refuses cards missing task-doc's lead brief labels on GATE= lanes.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_add_labels.py
"""
import importlib.machinery
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
READY = os.path.join(HERE, "..", "ready")
BIN = os.path.join(HERE, "..", "bin")
sys.path.insert(0, READY)

from test_tracker import HEADER, Sandbox, row  # noqa: E402

TASK_DOC_PATH = os.path.join(BIN, "task-doc")
TRACKER_PATH = os.path.join(BIN, "tracker")

FULL_NOTES = (
    "Problem: retries lose the key.\n"
    "Objective: keep the key across retries.\n"
    "Output format: one draft PR with tests.\n"
    "Tools and sources: src/app.py and its tests.\n"
    "Boundaries: leave the health check untouched.\n"
    "Evidence: 2026-12-20 log showed 3 dropped keys.\n"
    "Done when: (1) retries keep the key"
)


def load_source(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestTrackerAddLabels(Sandbox):
    NOTES = HEADER + ["Notes"]
    AC = HEADER + ["Acceptance criteria"]

    def set_gate(self, gate="bash run.sh"):
        self.conf_extra = f"GATE='{gate}'\n" if gate is not None else ""
        self.write_conf()

    def test_missing_boundaries_refused_and_full_card_added(self):
        self.set_gate("bash run.sh")
        self.put([row("T-101", "Existing")], header=self.NOTES)
        before = self.log("gh.log")

        missing_boundaries = FULL_NOTES.replace("Boundaries: leave the health check untouched.\n", "")
        r = self.tracker("add", "--type", "bug", "Keep retry key", "--notes", missing_boundaries)

        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("missing: Boundaries", r.stderr)
        td = load_source("task_doc_check", TASK_DOC_PATH)
        for label in td.LEAD_LABELS:
            self.assertIn(label, r.stderr)
        self.assertNotIn("-X PUT", self.log("gh.log")[len(before):])
        self.assertEqual(set(self.rows().keys()), {"T-101"})

        ok = self.tracker("add", "--type", "bug", "Keep retry key", "--notes", FULL_NOTES)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        new = self.rows()["T-102"]
        self.assertEqual(new["Status"], "Not started")
        self.assertEqual(new["Title"], "Keep retry key")

    def test_dry_run_repro_refuses_and_names_all_missing_labels(self):
        self.set_gate("bash routines/tests/run-changed.sh")
        self.put([row("T-101", "Existing")], header=self.NOTES)

        r = self.tracker("add", "--type", "chore", "--dry-run", "--notes", "Problem: x. Done when: (1) y", "probe")

        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        for label in ("Objective", "Output format", "Tools and sources", "Boundaries", "Evidence"):
            self.assertIn(label, r.stderr)
        self.assertIn("missing: Objective, Output format, Tools and sources, Boundaries, Evidence", r.stderr)
        self.assertNotIn("-X PUT", self.log("gh.log"))
        self.assertEqual(set(self.rows().keys()), {"T-101"})

    def test_each_required_label_is_enforced(self):
        self.set_gate("bash run.sh")
        self.put([], header=self.NOTES)
        checks = (
            ("Objective:", "Objective"),
            ("Output format:", "Output format"),
            ("Tools and sources:", "Tools and sources"),
            ("Boundaries:", "Boundaries"),
            ("Evidence:", "Evidence"),
            ("Done when:", "Done when"),
        )
        for prefix, name in checks:
            notes = "\n".join(line for line in FULL_NOTES.splitlines() if not line.startswith(prefix))
            r = self.tracker("add", "--type", "chore", f"Card missing {name}", "--notes", notes)
            self.assertNotEqual(r.returncode, 0, (name, r.stdout, r.stderr))
            self.assertIn(f"missing: {name}", r.stderr)
        self.assertEqual(self.rows(), {})

    def test_task_doc_label_aliases_are_accepted(self):
        self.set_gate("bash run.sh")
        self.put([], header=self.NOTES)
        aliased = (
            "Objective: keep the key.\n"
            "Output format: one PR.\n"
            "Source: src/app.py.\n"
            "Out of scope: docs.\n"
            "Repro: retries drop the key.\n"
            "Done when: (1) retries keep it"
        )
        r = self.tracker("add", "--type", "bug", "Aliased card", "--notes", aliased)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-1"]["Status"], "Not started")

    def test_project_without_gate_accepts_card_as_today(self):
        self.set_gate(None)
        self.put([row("T-101", "Existing")], header=self.NOTES)

        r = self.tracker("add", "--type", "chore", "probe", "--notes", "Problem: x. Done when: (1) y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Not started")

        self.set_gate("")
        r2 = self.tracker("add", "--type", "chore", "probe two", "--notes", "just a note")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.rows()["T-103"]["Status"], "Not started")

    def test_allow_incomplete_parks_card_with_reason_and_requires_reason(self):
        self.set_gate("bash run.sh")
        self.put([], header=self.NOTES)

        empty = self.tracker("add", "--type", "chore", "Bad", "--notes", "Problem: x", "--allow-incomplete", "   ")
        self.assertEqual(empty.returncode, 2)
        self.assertEqual(self.rows(), {})

        dry = self.tracker("add", "--type", "chore", "--dry-run", "Parked dry", "--notes", "Problem: x",
                           "--allow-incomplete", "waiting for log sample")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("Status=Parked", dry.stdout)
        self.assertIn("waiting for log sample", dry.stdout)
        self.assertEqual(self.rows(), {})

        ok = self.tracker("add", "--type", "chore", "Parked idea", "--notes", "Problem: x",
                          "--allow-incomplete", "waiting for log sample")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        new = self.rows()["T-1"]
        self.assertEqual(new["Status"], "Parked")
        self.assertIn("waiting for log sample", new["Notes"])

        complete = self.tracker("add", "--type", "chore", "Complete card", "--notes", FULL_NOTES,
                                "--allow-incomplete", "unused escape")
        self.assertEqual(complete.returncode, 0, complete.stderr)
        self.assertEqual(self.rows()["T-2"]["Status"], "Not started")

    def test_allow_incomplete_with_acceptance_criteria_stays_parked_not_blocked(self):
        self.set_gate("bash run.sh")
        self.put([], header=self.AC)

        r = self.tracker("add", "--type", "chore", "Parked ac", "--notes", "Needs the founder's ok on scope",
                         "--allow-incomplete", "filed for later review")
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.rows()["T-1"]
        self.assertEqual(new["Status"], "Parked")
        self.assertEqual(new["Blocker"], "")
        self.assertIn("filed for later review", new["Acceptance criteria"])

    def test_blocked_unready_filing_and_no_notes_and_note_are_unchecked(self):
        self.set_gate("bash run.sh")
        self.put([row("T-101", "Existing", **{"Acceptance criteria": "returns 200"})], header=self.AC)

        # Bare idea without --notes is still filed Blocked as today
        bare = self.tracker("add", "--type", "chore", "Bare idea")
        self.assertEqual(bare.returncode, 0, bare.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Blocked")

        # Card waiting on a founder decision is filed Blocked as today
        gated = self.tracker("add", "--type", "chore", "Gated", "--notes", "Refund flow; needs the founder's ok on fees")
        self.assertEqual(gated.returncode, 0, gated.stderr)
        self.assertEqual(self.rows()["T-103"]["Status"], "Blocked")

        # tracker note is never checked for brief labels
        noted = self.tracker("note", "T-101", "plain follow-up without labels")
        self.assertEqual(noted.returncode, 0, noted.stderr)

    def test_shares_lead_labels_with_task_doc(self):
        tr = load_source("tracker_mod_check", TRACKER_PATH)
        td = load_source("task_doc_check_shared", TASK_DOC_PATH)
        self.assertTrue(hasattr(td, "missing_lead_labels"))
        self.assertEqual(td.missing_lead_labels(FULL_NOTES), [])
        self.assertEqual(td.missing_lead_labels("Problem: x. Done when: (1) y"),
                         ["Objective", "Output format", "Tools and sources", "Boundaries", "Evidence"])
        # Ensure tracker does not hardcode its own copy of LEAD_LABELS
        self.assertFalse(hasattr(tr, "LEAD_LABELS"))
        self.assertEqual(tr.load_task_doc().LEAD_LABELS, td.LEAD_LABELS)


class TestNextOffersOnlyBuildableCards(Sandbox):
    """T-395: a Not started card task-doc --lead would refuse is not offered as NEW; the planner is told which labels it lacks."""
    AC = HEADER + ["Acceptance criteria"]

    def put_cards(self, gate="bash run.sh"):
        self.conf_extra = f"GATE='{gate}'\n" if gate else ""
        self.write_conf()
        thin = "Problem: x. Done when: (1) y"
        self.put([row("T-101", "Thin", **{"Acceptance criteria": thin}),
                  row("T-102", "Full", **{"Acceptance criteria": FULL_NOTES})], header=self.AC)

    def test_incomplete_card_is_not_offered_and_planner_is_told_why(self):
        self.put_cards()
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-102")
        self.assertNotIn("NEW T-101 | Thin", out)
        line = next(x for x in out if x.startswith("NEEDS BRIEF T-101"))
        self.assertIn("Objective, Output format, Tools and sources, Boundaries, Evidence", line)

    def test_json_lists_needs_brief(self):
        self.put_cards()
        import json
        d = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual([x["task"] for x in d["new"]], ["T-102"])
        self.assertEqual([x["task"] for x in d["needs_brief"]], ["T-101"])
        self.assertIn("Boundaries", d["needs_brief"][0]["missing"])

    def test_lane_without_gate_is_unchanged(self):
        self.put_cards(gate="")
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-101")

    def stub_task_doc(self, code, text):
        stub = os.path.join(self.d, "task-doc-stub")
        with open(stub, "w") as f:
            f.write(f"import sys\nif sys.argv[2] == 'T-101':\n    sys.stderr.write({text!r})\n    sys.exit({code})\n")
        return {"TASK_DOC_BIN": stub}

    def put_full(self):
        self.conf_extra = "GATE='bash run.sh'\nPROJECT=proj\n"
        self.write_conf()
        self.put([row("T-101", "Outside", **{"Acceptance criteria": FULL_NOTES}),
                  row("T-102", "Fine", **{"Acceptance criteria": FULL_NOTES})], header=self.AC)

    def test_every_other_task_doc_refusal_also_keeps_the_card_out_of_new(self):
        self.put_full()
        env = self.stub_task_doc(1, "T-101: card names files outside app: ../x.ts")
        out = self.tracker("next", env=env).stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-102")
        line = next(x for x in out if x.startswith("NEEDS BRIEF T-101"))
        self.assertIn("card names files outside app", line)

    def test_refused_cards_do_not_let_unchecked_ones_into_new(self):
        self.conf_extra = "GATE='bash run.sh'\nPROJECT=proj\n"
        self.write_conf()
        self.put([row(f"T-{n}", f"C{n}", **{"Acceptance criteria": FULL_NOTES}) for n in range(101, 131)], header=self.AC)
        import json
        stub = os.path.join(self.d, "td2")
        with open(stub, "w") as f:
            f.write("import sys\nif int(sys.argv[2][2:]) % 2:\n    sys.stderr.write('refused')\n    sys.exit(1)\n")
        d = json.loads(self.tracker("next", "--json", env={"TASK_DOC_BIN": stub}).stdout)
        self.assertEqual(len(d["new"]), 10)
        self.assertTrue(all(int(x["task"][2:]) % 2 == 0 for x in d["new"]))

    def test_missing_task_doc_fails_open(self):
        self.put_full()
        env = {"TASK_DOC_BIN": os.path.join(self.d, "none")}
        r = self.tracker("next", env=env)
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NEW T-101")

    def test_task_doc_crash_fails_open(self):
        self.put_full()
        out = self.tracker("next", env=self.stub_task_doc(2, "boom")).stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-101")

    def test_card_is_read_from_the_column_task_doc_reads(self):
        self.conf_extra = "GATE='bash run.sh'\nCRITERIA_COL=Spec\n"
        self.write_conf()
        self.put([row("T-101", "Thin", **{"Acceptance criteria": "Done when: (1) y", "Spec": FULL_NOTES})], header=HEADER + ["Spec", "Acceptance criteria"])
        out = self.tracker("next").stdout
        self.assertIn("NEEDS BRIEF T-101", out)


if __name__ == "__main__":
    unittest.main()
