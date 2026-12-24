#!/usr/bin/env python3
"""`tracker bundle` (T-316): the lead merges related queued cards into one build."""
import unittest

from test_tracker_audit import HEADER, AuditSandbox, row


class BundleTest(AuditSandbox):
    def rows(self, **extra):
        a = row("T-1", "lead", status="Not started"); a["Acceptance criteria"] = "Done when: (1) a"
        b = row("T-2", "member", status="Not started"); b["Acceptance criteria"] = "Done when: (1) b"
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
        self.assertEqual(got["T-1"]["Acceptance criteria"], "Done when: (1) a\nBundle: T-2")
        self.assertEqual(got["T-2"]["Depends on"], "T-1")
        r = self.bundle("T-1", "T-2")
        self.assertNotEqual(r.returncode, 0)

    def test_bundle_refuses_a_card_that_is_taken_or_not_ready(self):
        for extra in ({"Status": "Building"}, {"Acceptance criteria": ""}, {"Depends on": "T-7"}):
            self.rows(**extra)
            r = self.bundle("T-1", "T-2")
            self.assertNotEqual(r.returncode, 0, extra)
            self.assertIn("T-2", r.stderr)
            self.assertEqual(self.read_rows()["T-1"]["Acceptance criteria"], "Done when: (1) a")
        self.rows()
        self.assertNotEqual(self.bundle("T-1", "T-1").returncode, 0)


if __name__ == "__main__":
    unittest.main()
