#!/usr/bin/env python3
"""T-239: `tracker requeue T-n --note TEXT` puts a row with no live holder back in the queue as a leftover on its branch.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_requeue.py
"""
import os
import unittest

from test_tracker_audit import AuditSandbox, ago, row

NOTE = "Fix red check test on 0123456: FAILED tests/test_x.py::test_y"


class TestRequeue(AuditSandbox):
    def requeue(self, task="T-239", note=NOTE):
        return self.run_tracker("requeue", task, "--note", note, "--project", "proj-a")

    def test_01_stale_row_becomes_a_leftover_with_the_note(self):
        self.put_csv([row("T-239", status="In review", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", PR="#7", Updated=ago(10))])
        r = self.requeue()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()["T-239"]
        self.assertEqual((got["Status"], got["Holder"], got["Updated"], got["Branch"], got["PR"]), ("Building", "", "", "feat/t239-x", "#7"))
        self.assertIn(NOTE, got["Notes"])
        self.assertIn("feat/t239-x", r.stdout)

    def test_02_holderless_leftover_is_accepted(self):
        self.put_csv([row("T-239", status="Building", Branch="feat/t239-x")])
        self.assertEqual(self.requeue().returncode, 0)

    def test_03_live_holder_inside_the_lease_is_refused(self):
        self.put_csv([row("T-239", status="Building", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", Updated=ago(1))])
        before = self.read_rows()["T-239"]
        r = self.requeue()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.read_rows()["T-239"], before)

    def test_04_done_cancelled_parked_blocked_are_refused(self):
        for st in ("Done", "Cancelled", "Parked", "Blocked"):
            with self.subTest(st):
                self.put_csv([row("T-239", status=st, Branch="feat/t239-x")])
                before = self.read_rows()["T-239"]
                r = self.requeue()
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.read_rows()["T-239"], before)

    def test_05_note_is_required_and_task_must_exist(self):
        self.put_csv([row("T-239", status="Building", Branch="feat/t239-x")])
        self.assertEqual(self.run_tracker("requeue", "T-239", "--project", "proj-a").returncode, 2)
        self.assertEqual(self.requeue("T-999").returncode, 2)

    def test_06_usage_lists_requeue(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "bin", "tracker")) as f:
            self.assertIn("tracker requeue T-NNN", f.read())


if __name__ == "__main__":
    unittest.main()
