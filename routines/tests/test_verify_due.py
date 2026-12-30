#!/usr/bin/env python3
"""routines/bin/verify-due (T-245) against a fake `tracker` and `gh` on disk: no network, no tracker repo."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

VERIFY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "verify-due")

# waiting: prints rows.json; run-check: a command with "fail" exits 1; prove: a proof id; done: prints `done T-n`
FAKE_TRACKER = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE"]
a = sys.argv[1:]
with open(os.path.join(d, "calls"), "a") as fh:
    fh.write(json.dumps(a) + "\n")
if a[0] == "waiting":
    print(open(os.path.join(d, "rows.json")).read())
elif a[0] == "run-check":
    if "fail" in a[1]:
        print("secret output\nfailed: grep -q x exited 1")
        print("stage stderr text", file=sys.stderr)
        sys.exit(1)
elif a[0] == "prove":
    print(a[3] + " proof p-aaaaaaaa: exit 0")
elif a[0] == "done":
    print("done " + a[3])
'''
FAKE_GH = r'''#!/bin/sh
case "$1 $2" in
  "pr view") echo abc123 ;;
  "api "*) cat "$FAKE/compare" ;;
esac
'''


def row(task, cmd="prod-peek health", due=True, project="acme", kind="waiting", pr="#7"):
    return {"project": project, "task": task, "status": "Waiting", "pr": pr, "kind": kind, "due": due, "from": "", "check": "x", "cmd": cmd}


class VerifyDue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        for name, body in (("tracker", FAKE_TRACKER), ("gh", FAKE_GH)):
            path = os.path.join(self.d, name)
            with open(path, "w") as fh:
                fh.write(body)
            os.chmod(path, 0o755)
        self.env = {**os.environ, "FAKE": self.d, "PATH": self.d + os.pathsep + os.environ["PATH"], "TRACKER_CONF_DIR": self.d,
                    "VERIFY_DUE_TRACKER": os.path.join(self.d, "tracker"), "VERIFY_DUE_STATE": os.path.join(self.d, "state", "v.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.d, name), "w") as fh:
            fh.write(text)

    def run_due(self, rows, *args):
        self.write("rows.json", json.dumps(rows))
        self.write("calls", "")
        r = subprocess.run([sys.executable, VERIFY, *args], env=self.env, capture_output=True, text=True)
        with open(os.path.join(self.d, "calls")) as fh:
            return r, [json.loads(x) for x in fh]

    def test_closes_a_passing_row_notes_a_failing_one_skips_the_rest_and_counts_prose(self):
        r, calls = self.run_due([row("T-1"), row("T-2", cmd="prod-peek health fail"), row("T-3", due=False), row("T-4", cmd=""),
                                 row("T-5", cmd="", project="other"), row("T-6", kind="parked")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[1] for c in calls if c[0] == "run-check"], ["prod-peek health", "prod-peek health fail"])
        self.assertEqual([c[3] for c in calls if c[0] == "prove"], ["T-1"])  # a failing check stores no proof
        prove = next(c for c in calls if c[0] == "prove")
        self.assertEqual(prove[-4:], ["--", self.env["VERIFY_DUE_TRACKER"], "run-check", "prod-peek health"])
        self.assertEqual([c for c in calls if c[0] == "done"], [["done", "--project", "acme", "T-1", "--pr", "#7", "--proof", "p-aaaaaaaa"]])
        self.assertEqual([(c[3], c[4]) for c in calls if c[0] == "note"],
                         [("T-2", "the check command does not pass yet: failed: grep -q x exited 1")])
        self.assertIn("verify-due: acme: 1 prose checks need a command", r.stdout)
        self.assertIn("verify-due: other: 1 prose checks need a command", r.stdout)
        self.assertIn("1 closed, 1 failed, 0 not deployed", r.stdout)

    def test_a_row_that_keeps_failing_is_noted_weekly_three_times_per_command(self):
        state = self.env["VERIFY_DUE_STATE"]
        got = []
        for cmd in ("x fail",) * 5 + ("y fail",):
            if os.path.exists(state):  # a week passes
                with open(state) as fh:
                    seen = json.load(fh)
                seen["acme/T-2"]["noted"] = "2000-01-01"
                with open(state, "w") as fh:
                    json.dump(seen, fh)
            got.append(sum(c[0] == "note" for c in self.run_due([row("T-2", cmd=cmd)])[1]))
        self.assertEqual(got, [1, 1, 1, 0, 0, 1])
        self.assertEqual(sum(c[0] == "note" for c in self.run_due([row("T-2", cmd="y fail")])[1]), 0)  # same day

    def test_a_merge_that_has_not_reached_the_deploy_branch_is_not_checked(self):
        self.write("acme.conf", "CODE_REPO=o/r\nWORK_BASE=beta\nPROD_BRANCH=main # deploys\n")
        for status, proved in (("diverged", 0), ("behind", 0), ("ahead", 1), ("identical", 1)):
            self.write("compare", status + "\n")
            _, calls = self.run_due([row("T-1")])
            self.assertEqual(sum(c[0] == "run-check" for c in calls), proved, status)

    def test_the_deploy_branch_is_the_lanes_prod_branch(self):
        self.write("acme.conf", "CODE_REPO=o/r\nWORK_BASE=beta\nPROD_BRANCH=production\n")
        self.write("compare", "diverged\n")
        r, _ = self.run_due([row("T-1")])
        self.assertIn("o/r#7 is not on production yet", r.stdout)

    def test_dry_run_changes_nothing(self):
        r, calls = self.run_due([row("T-1")], "--dry-run")
        self.assertEqual([c[0] for c in calls], ["waiting"])
        self.assertIn("would run prod-peek health", r.stdout)


if __name__ == "__main__":
    unittest.main()
