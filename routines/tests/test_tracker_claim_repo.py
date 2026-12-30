#!/usr/bin/env python3
"""`tracker claim --repo OWNER/NAME` cuts the branch and worktree from that repo's clone with base main (T-296); release and beat find them there.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_claim_repo.py
"""
import json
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

    def claimed_in_scripts(self):
        self.put_csv([row("T-9", status="Not started", Notes="Problem: x.\nRepo: acme/scripts\nDone when: (1) y.")])
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/scripts", "--base", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        writef(self.log, "")
        return r.stdout.split("worktree=")[1].split()[0], r.stdout.split(" branch ")[1].split()[0]

    def test_release_from_anywhere_gives_back_a_row_claimed_in_another_repo(self):
        # T-118: build-task's release found no claim file in the project's clone, so the row held a lane with a cap of 1 for 6 h, twice
        for old_claim in (False, True):
            with self.subTest(claim_file_names_its_repo=not old_claim):
                wt, branch = self.claimed_in_scripts()
                f = os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt), "tracker-claim")
                claim = json.loads(readf(f))
                self.assertEqual(claim["repo"], "acme/scripts")
                if old_claim:
                    writef(f, json.dumps({k: v for k, v in claim.items() if k != "repo"}))
                r = self.run_tracker("release", "T-9", "--project", "proj-a")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(readf(self.log).split()[:3], ["--release", "acme/scripts", branch])
                got = json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)[0]
                self.assertEqual(got["holder"], "", got)
                sh("git", "worktree", "remove", "--force", wt, cwd=self.scripts)
                sh("git", "branch", "-D", branch, cwd=self.scripts)

    def test_a_card_that_names_a_repo_with_no_clone_is_still_released_from_its_own(self):
        self.put_csv([row("T-9", status="Not started", Notes="Repo: acme/nowhere")])
        self.assertEqual(self.run_tracker("claim", "T-9", "--project", "proj-a").returncode, 0)
        r = self.run_tracker("release", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("acme/app", readf(self.log).split("--release")[1])

    def test_a_holder_with_no_claim_file_is_released_only_after_its_lease(self):
        # T-330: the supervisor could not give back 4 to 6 dead rows a day: "no claim file for T-n here"
        held = {"status": "Claimed", "Holder": "gone:claude-1", "Run": "r1", "Branch": "feat/t9-thing"}
        self.put_csv([row("T-9", Updated=ago(1), **held)])
        r = self.run_tracker("release", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)[0]["holder"], "gone:claude-1")
        self.put_csv([row("T-9", Updated=ago(48), **held)])
        r = self.run_tracker("release", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)[0]
        self.assertEqual((got["holder"], got["branch"], got["status"]), ("", "feat/t9-thing", "Claimed"))

    def test_beat_records_the_pr_of_the_other_repo(self):
        _wt, branch = self.claimed_in_scripts()
        writef(os.path.join(self.env["FAKE_GH_DIR"], "prs__acme__scripts.json"), json.dumps([{"number": 7, "state": "OPEN", "headRefName": branch}]))
        r = self.run_tracker("beat", "T-9", "--project", "proj-a", "--status", "In review", "--pr", "7")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)[0]
        self.assertEqual((got["status"], got["pr"]), ("In review", "acme/scripts#7"))

    def test_t268_release_finds_overlay_claim_from_dated_repo_note(self):
        self.put_csv([row("T-9", status="Not started", Notes="Problem: x.\nRepo 2026-12-30: acme/scripts\nDone when: (1) y.")])
        r = self.run_tracker("claim", "T-9", "--project", "proj-a", "--repo", "acme/scripts", "--base", "dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.split("worktree=")[1].split()[0]
        branch = r.stdout.split(" branch ")[1].split()[0]
        writef(self.log, "")
        r = self.run_tracker("release", "T-9", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(readf(self.log).split()[:3], ["--release", "acme/scripts", branch])
        got = json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)[0]
        self.assertEqual(got["holder"], "", got)
        sh("git", "worktree", "remove", "--force", wt, cwd=self.scripts)
        sh("git", "branch", "-D", branch, cwd=self.scripts)


if __name__ == "__main__":
    unittest.main()
