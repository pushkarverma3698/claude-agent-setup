#!/usr/bin/env python3
"""routines/bin/task-status against a fixture tracker CSV, a stubbed gh and a throwaway clone (T-250).
No network, no model. Usage: python3 routines/tests/test_task_status.py"""
import json
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "ready"))
from test_tracker import Sandbox, row, sh, writef  # noqa: E402

BIN = os.path.join(HERE, "..", "bin", "task-status")
PR_VIEW = {"number": 7, "state": "OPEN", "isDraft": True, "headRefOid": "abcdef1234567890",
           "statusCheckRollup": [{"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"},
                                 {"name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"},
                                 {"name": "e2e", "status": "IN_PROGRESS", "conclusion": ""},
                                 {"context": "ci/legacy", "state": "PENDING"}]}


class TaskStatus(Sandbox):
    def setUp(self):
        super().setUp()
        self.clone = self.clones["a"]
        # a model on PATH that must never be called
        for name in ("claude", "codex", "agy"):
            writef(os.path.join(self.bin, name), f"#!/bin/sh\necho {name} >> {self.d}/model.log\n")
            os.chmod(os.path.join(self.bin, name), 0o755)
        sh("git", "checkout", "-q", "-b", "feat/t-2", cwd=self.clone)
        sh("git", "commit", "-q", "--allow-empty", "-m", "work", cwd=self.clone)
        sh("git", "update-ref", "refs/wip/T-1/20261230T000000Z", "HEAD", cwd=self.clone)
        self.put([row("T-1", "Held one", "Building", Holder="agent-x", Branch="feat/t-2", PR="7", **{"Next step": "finish the tests"}),
                  row("T-2", "Waiting one", "Waiting", Branch="feat/t-2", PR="", **{"Next step": "check prod Monday"}),
                  row("T-3", "Ready one", "Not started")])
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({"#7": PR_VIEW}))

    def status(self, task, project="proj-a"):
        env = dict(self.env, TASK_STATUS_TRACKER=os.path.join(HERE, "..", "bin", "tracker"))
        return subprocess.run([sys.executable, BIN, "--project", project, task], cwd=self.clone, env=env, capture_output=True, text=True)

    def snapshot(self):
        with open(os.path.join(self.fake, "tracker.csv")) as fh:
            return (sh("git", "status", "--porcelain", "--ignored", cwd=self.clone), sh("git", "for-each-ref", cwd=self.clone), fh.read())

    def test_held_row_with_pr_and_checks(self):
        t0 = time.time()
        p = self.status("T-1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertLess(time.time() - t0, 5)
        lines = p.stdout.splitlines()
        self.assertLess(len(lines), 40)
        out = p.stdout
        for want in ("Held one", "Building", "holder agent-x", "next: finish the tests", "heads/feat/t-2 tip", "wip: 1 ref(s)",
                     "PR #7 OPEN draft head abcdef1", "1 SUCCESS", "1 FAILURE", "1 PENDING", "failing: lint (FAILURE)"):
            self.assertIn(want, out)

    def test_waiting_row_without_pr(self):
        out = self.status("T-2").stdout
        self.assertIn("Waiting", out)
        self.assertIn("holder none", out)
        self.assertIn("next: check prod Monday", out)
        self.assertIn("PR: none on the row", out)

    def test_ready_row_has_no_branch_or_wip(self):
        out = self.status("T-3").stdout
        self.assertIn("Not started", out)
        self.assertIn("branch: none on the row", out)
        self.assertIn("no refs/wip saved work", out)

    def test_unknown_task_exits_1(self):
        p = self.status("T-99")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no row", p.stdout)

    def test_writes_nothing_and_calls_no_model(self):
        before = self.snapshot()
        self.assertEqual(self.status("T-1").returncode, 0)
        self.assertEqual(self.status("T-3").returncode, 0)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(os.path.exists(os.path.join(self.d, "model.log")))
        gh_log = self.log("gh.log")
        self.assertNotIn("PUT", gh_log)
        self.assertNotIn("--method", gh_log)
        self.assertNotIn("pr merge", gh_log)


if __name__ == "__main__":
    unittest.main()
