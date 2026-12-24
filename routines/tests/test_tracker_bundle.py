#!/usr/bin/env python3
"""`tracker bundle` (T-316): the lead merges related queued cards into one build."""
import json
import os
import unittest

from test_tracker_audit import HEADER, AuditSandbox, ago, row, writef


class BundleTest(AuditSandbox):
    def rows(self, **extra):
        a = row("T-1", "lead", status="Not started"); a["Acceptance criteria"] = "Files: x/a.py. Done when: (1) a"
        b = row("T-2", "member", status="Not started"); b["Acceptance criteria"] = "Files: x/a.py. Done when: (1) b"
        b.update(extra)
        self.put_csv([a, b], header=self.header())

    def header(self):
        return [*HEADER, "Acceptance criteria"]

    def bundle(self, *ids):
        return self.run_tracker("bundle", *ids, "--project", "proj-a")

    def test_bundle_marks_the_lead_and_holds_the_member(self):
        self.rows()
        r = self.bundle("T-1", "T-2")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()
        self.assertEqual(got["T-1"]["Acceptance criteria"], "Files: x/a.py. Done when: (1) a\nBundle: T-2")
        self.assertEqual(got["T-2"]["Depends on"], "T-1")
        r = self.bundle("T-1", "T-2")
        self.assertNotEqual(r.returncode, 0)

    def test_bundle_refuses_a_card_that_is_taken_or_not_ready(self):
        for extra in ({"Status": "Building"}, {"Acceptance criteria": ""}, {"Depends on": "T-7"}):
            self.rows(**extra)
            r = self.bundle("T-1", "T-2")
            self.assertNotEqual(r.returncode, 0, extra)
            self.assertIn("T-2", r.stderr)
            self.assertEqual(self.read_rows()["T-1"]["Acceptance criteria"], "Files: x/a.py. Done when: (1) a")
        self.rows()
        self.assertNotEqual(self.bundle("T-1", "T-1").returncode, 0)

    def test_bundle_refuses_cards_that_share_no_file(self):
        self.rows(**{"Acceptance criteria": "Files: y/b.py. Done when: (1) b"})
        r = self.bundle("T-1", "T-2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("shares no file", r.stderr)

    def test_a_lead_with_a_doc_is_refused(self):
        self.rows()
        got = self.read_rows(); got["T-1"]["Doc"] = "docs/T-1.md"
        self.put_csv([got["T-1"], got["T-2"]], header=[*self.header(), "Doc"])
        r = self.bundle("T-1", "T-2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hand-written doc", r.stderr)

    def test_a_finished_lead_does_not_hold_its_member_forever(self):
        self.rows()
        lead = row("T-9", "old lead", status="Cancelled"); lead["Acceptance criteria"] = "Done when: (1) z\nBundle: T-2"
        got = self.read_rows()
        self.put_csv([got["T-1"], got["T-2"], lead], header=self.header())
        r = self.bundle("T-1", "T-2")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_one_merged_pr_with_two_closes_lines_closes_both(self):
        self.rows()
        self.assertEqual(self.bundle("T-1", "T-2").returncode, 0)
        writef(os.path.join(self.fake, "prs.json"), json.dumps(
            [{"number": 7, "state": "MERGED", "mergedAt": ago(1), "headRefName": "feat/t1-lead", "body": "Closes T-1\nCloses T-2\n"}]))
        r = self.run_tracker("sync", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()
        self.assertEqual([(got[t]["Status"], got[t]["PR"]) for t in ("T-1", "T-2")], [("Done", "#7")] * 2)


if __name__ == "__main__":
    unittest.main()
