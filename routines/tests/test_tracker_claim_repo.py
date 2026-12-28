#!/usr/bin/env python3
"""`tracker claim --repo OWNER/NAME` cuts the branch and worktree from that repo's clone with base main (T-296).
No network, stdlib only. Usage: python3 routines/tests/test_tracker_claim_repo.py
"""
import os
import unittest

from test_tracker_audit import AuditSandbox, ago, readf, row, sh, writef


class TestClaimRepo(AuditSandbox):
    def setUp(self):
        super().setUp()
        self.scripts = os.path.join(self.d, "work", "scripts")
        sh("git", "clone", "-q", self.origin, self.scripts)
        sh("git", "config", "user.email", "t@example.invalid", cwd=self.scripts)
        sh("git", "config", "user.name", "t", cwd=self.scripts)
        self.log = os.path.join(self.d, "cb.log")
        cb = os.path.join(self.bin, "cb-log")
        writef(cb, f'#!/usr/bin/env bash\necho "$@" >> {self.log}\nexec {self.bin}/claim-branch "$@"\n')
        os.chmod(cb, 0o755)
        self.env["TRACKER_CLAIM_BRANCH"] = cb
        self.write_conf("proj-a", extra="WORK_BASE=develop\n")   # the project's base is not main
        self.put_csv([row("T-9", status="Not started")])

    def test_the_branch_and_worktree_come_from_the_named_repo(self):
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/scripts", "--base", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        args = readf(self.log).split()
        self.assertEqual((args[0], args[2]), ("acme/scripts", "dev"), args)
        wt = r.stdout.split("worktree=")[1].split()[0]
        self.assertTrue(wt.startswith(os.path.join(self.scripts, ".claude", "worktrees")), wt)
        self.assertEqual(os.path.realpath(sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=wt)), os.path.realpath(os.path.join(self.scripts, ".git")))

    def test_a_repo_with_no_clone_is_refused(self):
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/nowhere")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no clone of acme/nowhere", r.stderr)

    def test_a_leftover_the_projects_own_repo_holds_does_not_refuse_a_card_for_another_repo(self):
        # T-118: the leftover check looked for held worktrees and merged PRs in the card's repo, so it refused every run
        sh("git", "worktree", "add", "-q", "-b", "feat/t8-held", os.path.join(self.d, "wt-t8"), "origin/main", cwd=self.repo)
        writef(os.path.join(self.d, "wt-t8", "unsaved.txt"), "x\n")
        self.put_csv([row("T-8", status="Claimed", Holder="", Branch="feat/t8-held", Updated=ago(10)), row("T-9", status="Not started")])
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/scripts", "--base", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_free_leftover_still_comes_first(self):
        self.put_csv([row("T-8", status="Claimed", Holder="", Branch="", Updated=ago(10)), row("T-9", status="Not started")])
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/scripts", "--base", "dev")
        self.assertEqual(r.returncode, 4, r.stderr)


if __name__ == "__main__":
    unittest.main()
