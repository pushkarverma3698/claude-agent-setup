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


if __name__ == "__main__":
    unittest.main()
