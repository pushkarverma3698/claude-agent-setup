#!/usr/bin/env python3
"""A leftover whose branch claim-branch reports as held (another session reserved it) must not stop the lane (T-335, 2026-12-26:
a chore(claim) commit on T-458's branch made `claim` refuse every new row with "leftover first" for 6 h).
No network, stdlib only. Usage: python3 routines/tests/test_tracker_leftover_held.py
"""
import json
import os
import unittest

from test_tracker_audit import AuditSandbox, ago, readf, row, sh, writef

BR = "feat/t8-held"
SHA = "a" * 40


class TestLeftoverHeld(AuditSandbox):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.d, "cb.log")
        self.envlog = os.path.join(self.d, "cb-env.log")
        self.held = os.path.join(self.d, "held-branches")
        writef(self.held, "")
        cb = os.path.join(self.bin, "cb-check")
        writef(cb, f'''#!/usr/bin/env bash
echo "$@" >> {self.log}
echo "CLAIM_HOURS=$CLAIM_HOURS" >> {self.envlog}
if [ "$1" = --check ]; then
  grep -qx "$3" {self.held} && {{ echo "claim-branch: $3 was claimed 0h ago, someone holds the task: pick other work" >&2; exit 3; }}
  exit 0
fi
exec {self.bin}/claim-branch "$@"
''')
        os.chmod(cb, 0o755)
        self.env["TRACKER_CLAIM_BRANCH"] = cb
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([{"ref": f"refs/heads/{BR}", "object": {"sha": SHA}}]))
        writef(os.path.join(self.fake, "commits.json"), json.dumps({SHA: ago(0.5)}))
        sh("git", "push", "-q", "origin", f"{self.base_sha}:refs/heads/{BR}", cwd=self.repo)

    def run_in(self, cwd, *args):
        import subprocess, sys
        return subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "tracker"), *args],
                              cwd=cwd, env=self.env, capture_output=True, text=True)

    def rows(self, pr=""):
        self.put_csv([row("T-8", status="Building", Holder="", Branch=BR, PR=pr, Updated=ago(10)), row("T-9", status="Not started")])

    def hold(self):
        writef(self.held, BR + "\n")

    def test_claim_skips_a_leftover_claim_branch_holds(self):
        self.rows()
        self.hold()
        r = self.run_tracker("claim", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_claim_still_puts_a_free_leftover_first(self):
        self.rows()
        r = self.run_tracker("claim", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("T-8", r.stderr)

    def test_next_does_not_offer_a_leftover_claim_would_refuse(self):
        self.rows(pr="#489")
        self.hold()
        d = json.loads(self.run_tracker("next", "--json", "--project", "proj-a").stdout)
        self.assertEqual(d["next"], {"kind": "NEW", "task": "T-9", "type": "feature"})
        self.assertEqual([x["task"] for x in d["leftover"]], [])
        self.assertEqual([x["task"] for x in d["held"]], ["T-8"])

    def test_next_records_the_reservation_as_the_row_holder(self):
        self.rows(pr="#489")
        self.hold()
        self.run_tracker("next", "--json", "--project", "proj-a")
        got = self.read_rows()["T-8"]
        self.assertTrue(got["Holder"], got)
        self.assertNotEqual(got["Updated"], ago(10))
        # the row is held now, so the claim of T-8 itself is refused like claim-branch would
        self.assertEqual(self.run_tracker("claim", "T-8", "--project", "proj-a").returncode, 3)

    def test_next_still_offers_a_free_leftover_first(self):
        self.rows()
        d = json.loads(self.run_tracker("next", "--json", "--project", "proj-a").stdout)
        self.assertEqual((d["next"]["kind"], d["next"]["task"]), ("LEFTOVER", "T-8"))
        self.assertEqual(self.read_rows()["T-8"]["Holder"], "")

    def test_reserve_makes_the_reserving_session_the_holder_and_moves_a_pr_row_to_in_review(self):
        self.rows(pr="#489")
        r = self.run_tracker("reserve", BR, "--claim", SHA, "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()["T-8"]
        self.assertEqual(got["Status"], "In review")
        self.assertEqual(got["Holder"], "vps:run12345:" + got["Holder"].split(":")[-1])
        self.assertEqual(self.run_tracker("claim", "T-9", "--project", "proj-a").returncode, 0)

    def test_reserve_keeps_the_status_of_a_row_with_no_pr_and_lets_the_session_beat(self):
        self.rows()
        cwd = os.path.join(self.d, "wt")
        sh("git", "clone", "-q", self.origin, cwd)
        r = self.run_in(cwd, "reserve", BR, "--claim", SHA, "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_rows()["T-8"]["Status"], "Building")
        b = self.run_in(cwd, "beat", "T-8", "--next", "lead fix", "--project", "proj-a")
        self.assertEqual(b.returncode, 0, b.stderr)

    def test_reserve_leaves_a_row_another_session_holds(self):
        self.put_csv([row("T-8", status="Building", Holder="other:run:abc", Branch=BR, Updated=ago(1))])
        r = self.run_tracker("reserve", BR, "--project", "proj-a")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(self.read_rows()["T-8"]["Holder"], "other:run:abc")

    def test_a_held_leftover_with_an_old_tip_and_a_fresh_snapshot_is_not_offered(self):
        # the tip is 10 h old, claim-branch holds the branch for a fresh refs/wip snapshot: Updated must not be the old tip time
        writef(os.path.join(self.fake, "commits.json"), json.dumps({SHA: ago(10)}))
        self.rows()
        self.hold()
        d = json.loads(self.run_tracker("next", "--json", "--project", "proj-a").stdout)
        self.assertEqual([x["task"] for x in d["leftover"]], [])
        self.assertEqual(d["next"]["task"], "T-9")

    def test_the_check_uses_the_lease_as_claim_hours(self):
        self.rows()
        self.run_tracker("next", "--json", "--project", "proj-a")
        self.assertIn("--check acme/app " + BR, readf(self.log))
        self.assertIn("CLAIM_HOURS=6", readf(self.envlog))


if __name__ == "__main__":
    unittest.main()
