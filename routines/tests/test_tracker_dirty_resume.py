#!/usr/bin/env python3
"""A leftover whose dead run left unsaved edits must still be claimable: `claim-branch --resume` merges the base in, and
those edits used to block the merge for good (T-116, 2026-12-22).
No network, stdlib only. Usage: python3 routines/tests/test_tracker_dirty_resume.py
"""
import json
import os
import unittest

from test_tracker_audit import AuditSandbox, ago, readf, row, sh, writef

BR = "feat/t9-x"
LINES = "".join(f"line {i}\n" for i in range(1, 21))


class TestDirtyResume(AuditSandbox):
    def leftover(self, mine, theirs):
        """A worktree with unsaved `mine`, while origin's branch has moved on to `theirs` (the resumed claim)."""
        writef(os.path.join(self.repo, "f.txt"), LINES)
        sh("git", "commit", "-qam", "long file", cwd=self.repo)
        sh("git", "push", "-q", "origin", "HEAD:main", f"HEAD:refs/heads/{BR}", cwd=self.repo)
        self.wt = os.path.join(self.d, "wt-t9")
        sh("git", "fetch", "-q", "origin", cwd=self.repo)
        sh("git", "worktree", "add", "-q", "--track", "-b", BR, self.wt, f"origin/{BR}", cwd=self.repo)
        writef(os.path.join(self.repo, "f.txt"), theirs)
        sh("git", "commit", "-qam", "base moved", cwd=self.repo)
        sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{BR}", cwd=self.repo)
        writef(os.path.join(self.wt, "f.txt"), mine)
        writef(os.path.join(self.wt, "new.txt"), "new file\n")
        writef(os.path.join(self.fake, "refs.json"), json.dumps([{"ref": f"refs/heads/{BR}", "object": {"sha": sh("git", "rev-parse", "HEAD", cwd=self.repo)}}]))
        # Expired-holder leftover (holderless leftovers save to refs/wip/<task>/<UTC stamp> and start from origin, T-318).
        self.put_csv([row("T-9", status="Building", Holder="dead:run:1", Branch=BR, Updated=ago(10))])
        return self.run_tracker("claim", "T-9", "--project", "proj-a")

    def assert_claimed(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(self.wt, r.stdout)
        self.assertEqual(self.read_rows()["T-9"]["Status"], "Claimed")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.wt), "")
        sh("git", "merge-base", "--is-ancestor", f"origin/{BR}", "HEAD", cwd=self.wt)

    def test_edits_that_merge_are_committed_and_kept(self):
        r = self.leftover(LINES.replace("line 1\n", "mine\n"), LINES.replace("line 20\n", "theirs\n"))
        self.assert_claimed(r)
        got = readf(os.path.join(self.wt, "f.txt"))
        self.assertTrue(got.startswith("mine\n") and got.endswith("theirs\n"), got)
        self.assertEqual(readf(os.path.join(self.wt, "new.txt")), "new file\n")

    def test_edits_that_conflict_are_kept_on_a_wip_branch(self):
        r = self.leftover(LINES.replace("line 1\n", "mine\n"), LINES.replace("line 1\n", "theirs\n"))
        self.assert_claimed(r)
        self.assertTrue(readf(os.path.join(self.wt, "f.txt")).startswith("theirs\n"))
        keep = sh("git", "for-each-ref", "--format=%(refname:short)", "refs/heads/wip/", cwd=self.repo)
        self.assertIn(keep, r.stderr)
        self.assertTrue(sh("git", "show", f"{keep}:f.txt", cwd=self.repo).startswith("mine"))
        self.assertEqual(sh("git", "show", f"{keep}:new.txt", cwd=self.repo), "new file")


if __name__ == "__main__":
    unittest.main()
