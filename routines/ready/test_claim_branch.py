#!/usr/bin/env python3
"""Tests for claim-branch --resume refusing while another worktree has unpushed work: python3 -m unittest test_claim_branch
(local git only; a fake gh stands in for the GitHub API)."""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
# the repo's copy, else the installed one (on the VPS the tests sit in ~/work, claim-branch in /usr/local/bin)
CLAIM = next(p for p in (os.path.join(HERE, "..", "bin", "claim-branch"), shutil.which("claim-branch") or "") if os.path.exists(p))
FAKE_GH = """#!/usr/bin/env bash
[ -z "$FAKE_GH_LOG" ] || echo "$*" >> "$FAKE_GH_LOG"
case "$*" in
  *"git/ref/wip/"*) [ -n "$FAKE_WIP_DATE" ] || exit 1; echo WIPSHA ;;
  *"git/commits/WIPSHA "*) echo "$FAKE_WIP_DATE" ;;
  *"git/ref/heads/"*) echo 1111111111111111111111111111111111111111 ;;
  *"PATCH"*) ;;
  *"--jq .tree.sha"*) echo 2222222222222222222222222222222222222222 ;;
  *"git/commits -f"*) echo CLAIMSHA ;;
  *"git/commits/"*) echo "${FAKE_TIP:-feat(x):_work 2026-01-01T00:00:00Z -}" ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
"""


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


class ResumeRespectsWorktrees(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.g("init", "-q", "--bare", os.path.join(d, "owner", "repo.git"))
        self.g("clone", "-q", os.path.join(d, "owner", "repo.git"), os.path.join(d, "work", "repo"))
        self.clone = os.path.join(d, "work", "repo")
        write(os.path.join(self.clone, "a.txt"), "1")
        self.g("add", ".", cwd=self.clone)
        self.g("commit", "-qm", "c1", cwd=self.clone)
        self.g("push", "-q", "-u", "origin", "HEAD:main", cwd=self.clone)
        self.wt = os.path.join(self.clone, ".claude", "worktrees", "t1-x")
        self.g("worktree", "add", "-q", "-b", "feat/t1-x", self.wt, cwd=self.clone)
        self.g("push", "-q", "-u", "origin", "feat/t1-x", cwd=self.wt)
        os.makedirs(os.path.join(d, "bin"))
        gh = os.path.join(d, "bin", "gh")
        write(gh, FAKE_GH)
        os.chmod(gh, 0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def g(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd or self.d,
                              check=True, capture_output=True)

    def resume(self, cwd, wip_date="", tip="", mode="--resume", **extra):
        env = dict(os.environ, HOME=self.d, FAKE_WIP_DATE=wip_date, FAKE_TIP=tip, PATH=os.path.join(self.d, "bin") + os.pathsep + os.environ["PATH"],
                   FAKE_GH_LOG=os.path.join(self.d, "gh.log"), **extra)
        env.pop("CLAIM_REPO_DIR", None)
        env.pop("TRACKER_CLAIMING", None) if "TRACKER_CLAIMING" not in extra else None
        return subprocess.run([CLAIM, mode, "owner/repo", "feat/t1-x"], cwd=cwd, env=env,
                              capture_output=True, text=True)

    def gh_log(self):
        p = os.path.join(self.d, "gh.log")
        return open(p).read() if os.path.exists(p) else ""

    def fake_tracker(self, rc=0):
        p = os.path.join(self.d, "bin", "tracker")
        write(p, f'#!/usr/bin/env bash\necho "$@" >> {self.d}/tracker.log\nexit {rc}\n')
        os.chmod(p, 0o755)

    def tracker_log(self):
        p = os.path.join(self.d, "tracker.log")
        return open(p).read() if os.path.exists(p) else ""

    def test_check_says_free_without_pushing_anything(self):
        r = self.resume(self.d, mode="--check")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), r.stderr)
        log = self.gh_log()
        self.assertNotIn("git/commits -f", log)
        self.assertNotIn("PATCH", log)

    def test_check_refuses_where_resume_would_and_pushes_nothing(self):
        now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
        for kw in ({"tip": f"chore(claim):_reserve {now} -"}, {"tip": f"wip:_work {now} -"}, {"wip_date": now}):
            with self.subTest(kw=kw):
                r = self.resume(self.d, mode="--check", **kw)
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertNotIn("PATCH", self.gh_log())
        write(os.path.join(self.wt, "b.txt"), "2")
        self.assertEqual(self.resume(self.d, mode="--check").returncode, 3)

    def test_resume_makes_the_session_the_row_holder(self):
        # T-335: a hand reservation (lead fix on a PR) wrote no row, so the row stayed a holderless leftover
        self.fake_tracker()
        r = self.resume(self.d)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)
        self.assertEqual(self.tracker_log().strip(), "reserve feat/t1-x --claim CLAIMSHA")

    def test_resume_by_tracker_claim_does_not_reserve_twice(self):
        self.fake_tracker()
        r = self.resume(self.d, TRACKER_CLAIMING="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.tracker_log(), "")

    def test_a_failed_reserve_does_not_fail_the_claim(self):
        self.fake_tracker(rc=3)
        r = self.resume(self.d)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)
        self.assertIn("tracker reserve failed", r.stderr)

    def test_a_refused_resume_reserves_nothing(self):
        self.fake_tracker()
        write(os.path.join(self.wt, "b.txt"), "2")
        self.assertEqual(self.resume(self.d).returncode, 3)
        self.assertEqual(self.tracker_log(), "")

    def test_refused_while_another_worktree_is_dirty(self):
        write(os.path.join(self.wt, "b.txt"), "2")
        r = self.resume(self.d)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn(".claude/worktrees/t1-x: 0 commit(s) ahead, 1 uncommitted file(s)", r.stderr)

    def test_refused_while_another_worktree_has_unpushed_commits(self):
        self.g("commit", "--allow-empty", "-qm", "c2", cwd=self.wt)
        r = self.resume(self.clone)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("1 commit(s) ahead", r.stderr)

    def test_allowed_when_clean(self):
        r = self.resume(self.d)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)

    def test_refused_while_a_wip_snapshot_is_fresh(self):
        # 2026-11-06: a session on another machine pushes refs/wip/<branch> every turn (wip-save): it is still working
        now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
        r = self.resume(self.d, wip_date=now)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("WIP snapshot", r.stderr)

    def test_allowed_when_the_wip_snapshot_is_old(self):
        r = self.resume(self.d, wip_date="2026-01-01T00:00:00Z")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)

    def test_refused_while_the_tip_is_fresh(self):
        now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
        r = self.resume(self.d, tip=f"wip:_work {now} -")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("pushed 0h ago", r.stderr)

    def test_allowed_at_once_when_the_tip_hands_the_branch_off(self):
        # 2026-12-21 (T-236): a branch saved from a dead session carries `Handoff: free`, so its lane need not idle 2 hours
        now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
        r = self.resume(self.d, wip_date=now, tip=f"wip:_work {now} free")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CLAIMSHA", r.stdout)

    def test_a_handoff_still_respects_a_dirty_worktree(self):
        now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
        write(os.path.join(self.wt, "a.txt"), "dirty")
        r = self.resume(self.d, tip=f"wip:_work {now} free")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_allowed_from_its_own_worktree(self):
        write(os.path.join(self.wt, "b.txt"), "2")
        r = self.resume(self.wt)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)


NEW_GH = """#!/usr/bin/env bash
echo "$*" >> "$GH_LOG"
case "$*" in
  *"git/ref/heads/task/issue-42-login "*) exit 1 ;;
  *"git/ref/heads/production "*) echo PRODSHA ;;
  *"git/ref/heads/beta "*) echo BETASHA ;;
  *"git/matching-refs/"*) echo "refs/heads/task/issue-42-old=OLDSHA" ;;
  *"compare/"*) echo "${FAKE_AHEAD:-0}" ;;
  *"commits/OLDSHA/pulls"*) echo "${FAKE_MERGED:-0}" ;;
  *"git/commits/OLDSHA "*) echo "feat: merged work" ;;
  *"--jq .tree.sha"*) echo TREE ;;
  *"git/commits -f"*) echo CLAIMSHA ;;
  *"git/refs -f"*) ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
"""


RELEASE_GH = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
  "pr list"*"--state open"*) echo "${FAKE_OPEN_BASE-main}" ;;
  "pr list"*) echo "$FAKE_PRS" ;;
  *"-X DELETE"*) ;;
  *"git/commits -f"*) echo AGEDSHA ;;
  *"graphql"*) [ "$(grep -c graphql "$FAKE_LOG")" -gt "${FAKE_CAS_FAILS:-0}" ] || exit 1 ;;
  *"compare/"*) echo "${FAKE_PARENT_AHEAD:-1}" ;;
  "api repos/owner/repo --jq .node_id") echo REPOID ;;
  *"git/ref/heads/"*) [ "$FAKE_NOBRANCH" = 1 ] && exit 1
    [ -n "$FAKE_MOVED" ] && grep -q graphql "$FAKE_LOG" && { echo 3333333333333333333333333333333333333333; exit 0; }
    echo 1111111111111111111111111111111111111111 ;;
  *"git/commits/1111111111111111111111111111111111111111 --jq [(.parents"*) [ -z "$FAKE_TIP" ] && exit 1; echo "$FAKE_TIP" ;;
  *"git/commits/2222222222222222222222222222222222222222 "*) echo "$FAKE_PARENT_TREE" ;;
  *"git/commits/"*) echo "$FAKE_SUBJECT" ;;
  *) echo "fake gh: unexpected $*" >&2; exit 1 ;;
esac
"""


class NewClaimAnyRepo(unittest.TestCase):
    """2026-10-30: the same-task check was limited to one repo (feat/t<id>- prefix, its integration branch)."""
    def run_claim(self, policy, ahead="0", merged="0"):
        d = self.tmp.name
        write(os.path.join(d, "bin", "gh"), NEW_GH)
        os.chmod(os.path.join(d, "bin", "gh"), 0o755)
        write(os.path.join(d, "policy.json"), policy)
        env = dict(os.environ, HOME=d, GH_LOG=os.path.join(d, "gh.log"), ROUTINE_POLICY=os.path.join(d, "policy.json"),
                   FAKE_AHEAD=ahead, FAKE_MERGED=merged,
                   PATH=os.path.join(d, "bin") + os.pathsep + os.environ["PATH"])
        env.pop("INTEGRATION", None)
        r = subprocess.run([CLAIM, "o/api", "task/issue-42-login", "production"], cwd=d, env=env,
                           capture_output=True, text=True)
        with open(os.path.join(d, "gh.log")) as f:
            return r, f.read()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, "bin"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_issue_branch_is_checked_for_same_task_holders_against_the_policy_merge_base(self):
        r, log = self.run_claim('{"repos":{"o/api":{"bases":["beta","production"]}}}')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)
        self.assertIn("git/matching-refs/heads/task/issue-42- ", log)
        self.assertIn("compare/BETASHA...OLDSHA", log)

    def test_repo_without_a_policy_entry_uses_the_claim_base(self):
        r, log = self.run_claim('{"repos":{}}')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("compare/PRODSHA...OLDSHA", log)

    def test_squash_merged_branch_is_history_not_a_holder(self):
        # 2026-12-10: PR #103 was squash-merged, its branch stayed 2 commits ahead of main, and claim exited 3 forever
        r, log = self.run_claim('{"repos":{}}', ahead="2", merged="1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "CLAIMSHA"), r.stderr)
        self.assertIn("commits/OLDSHA/pulls", log)

    def test_branch_ahead_without_a_merged_pr_still_holds(self):
        r, _ = self.run_claim('{"repos":{}}', ahead="2", merged="0")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("held by task/issue-42-old", r.stderr)


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.tmp.name, "bin"))
        gh = os.path.join(self.tmp.name, "bin", "gh")
        write(gh, RELEASE_GH)
        os.chmod(gh, 0o755)
        self.log = os.path.join(self.tmp.name, "calls.log")

    def tearDown(self):
        self.tmp.cleanup()

    def release(self, subject="chore(claim): reserve b for one session", prs="0", nobranch="0",
                tip="1\t2222222222222222222222222222222222222222\tTREE", parent_tree="TREE", calls_out=None, own=()):
        env = dict(os.environ, PATH=os.path.join(self.tmp.name, "bin") + os.pathsep + os.environ["PATH"],
                   FAKE_SUBJECT=subject, FAKE_PRS=prs, FAKE_NOBRANCH=nobranch, FAKE_LOG=self.log,
                   FAKE_TIP=tip, FAKE_PARENT_TREE=parent_tree)
        r = subprocess.run([CLAIM, "--release", "owner/repo", "feat/t1-x", *own], env=env, capture_output=True, text=True)
        calls = open(self.log).read() if os.path.exists(self.log) else ""
        if calls_out is not None:
            calls_out.append(calls)
        return r, "-X DELETE" in calls

    def test_claim_only_branch_without_pr_is_deleted(self):
        r, deleted = self.release()
        self.assertEqual((r.returncode, r.stdout.strip(), deleted), (0, "released", True), r.stderr)

    def test_branch_with_work_is_kept(self):
        r, deleted = self.release(subject="feat(x): work (T-1)")
        self.assertEqual((r.returncode, deleted), (3, False), r.stderr)

    def test_branch_with_a_pr_is_kept(self):
        r, deleted = self.release(prs="1")
        self.assertEqual((r.returncode, deleted), (3, False), r.stderr)

    def test_kept_pr_branch_gives_back_its_empty_claim_commit(self):
        # 2026-12-18: T-177 was claimed and released within a minute; its PR branch kept the claim commit as its tip,
        # so `next` offered the leftover and `claim` refused it for the 6h lease, and the whole project queue stuck.
        calls = []
        r, deleted = self.release(prs="1", calls_out=calls)
        self.assertEqual((r.returncode, deleted), (3, False), r.stderr)
        # compare-and-swap: GitHub refuses it when the tip is no longer the claim commit (a push that landed in between)
        self.assertIn("beforeOid:$before", calls[0])
        self.assertIn("-f ref=refs/heads/feat/t1-x -f before=1111111111111111111111111111111111111111 "
                      "-f after=2222222222222222222222222222222222222222", calls[0])
        self.assertNotIn("-X PATCH", calls[0])
        self.assertIn("took back", r.stderr)

    def setenv(self, k, v):
        os.environ[k] = v
        self.addCleanup(os.environ.pop, k)

    def test_one_failed_update_is_retried(self):
        self.setenv("FAKE_CAS_FAILS", "1")
        r, _ = self.release(prs="1")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("took back", r.stderr)

    def test_pr_that_holds_only_the_claim_gets_an_aged_claim(self):
        # its parent is the base commit: GitHub closes a PR moved there. A fresh claim tip would block the next claim for the
        # lease, so the tip becomes the same empty commit with an old date
        self.setenv("FAKE_PARENT_AHEAD", "0")
        calls = []
        r, deleted = self.release(prs="1", calls_out=calls)
        self.assertEqual((r.returncode, deleted), (3, False), r.stderr)
        self.assertIn("committer[date]=2000-01-01T00:00:00Z", calls[0])
        self.assertIn("parents[]=2222222222222222222222222222222222222222", calls[0])
        self.assertIn("-f before=1111111111111111111111111111111111111111 -f after=AGEDSHA", calls[0])
        self.assertIn("only the claim", r.stderr)

    def test_another_sessions_claim_is_left_alone(self):
        # its --resume pushed a new claim while our row still named us: neither rewound nor deleted
        for prs in ("1", "0"):
            calls = []
            r, deleted = self.release(prs=prs, own=["4" * 40], calls_out=calls)
            self.assertEqual((r.returncode, deleted), (3, False), r.stderr)
            self.assertNotIn("graphql", calls[0])
            self.assertIn("another session", r.stderr)

    def test_own_claim_is_taken_back(self):
        r, _ = self.release(prs="1", own=["1" * 40])
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("took back", r.stderr)

    def test_claim_on_a_merged_prs_branch_is_rewound(self):
        # merged with a merge commit: the parent is in the base too, but no open PR can be closed by the move
        self.setenv("FAKE_PARENT_AHEAD", "0")
        self.setenv("FAKE_OPEN_BASE", "")
        r, _ = self.release(prs="1")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("took back", r.stderr)

    def test_a_push_during_release_is_kept_and_reported(self):
        self.setenv("FAKE_CAS_FAILS", "9")
        self.setenv("FAKE_MOVED", "1")
        r, deleted = self.release(prs="1")
        self.assertEqual((r.returncode, deleted), (3, False), r.stderr)
        self.assertNotIn("took back", r.stderr)
        self.assertIn("moved", r.stderr)

    def test_failed_update_is_an_error_not_kept(self):
        self.setenv("FAKE_CAS_FAILS", "9")
        r, deleted = self.release(prs="1")
        self.assertEqual((r.returncode, deleted), (2, False), r.stderr)
        self.assertIn("could not take back", r.stderr)

    def test_claim_commit_that_changed_files_is_not_rewound(self):
        calls = []
        r, _ = self.release(prs="1", parent_tree="OTHERTREE", calls_out=calls)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertNotIn("graphql", calls[0])

    def test_merge_commit_is_not_rewound(self):
        calls = []
        r, _ = self.release(prs="1", tip="2\t2222222222222222222222222222222222222222\tTREE", calls_out=calls)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertNotIn("graphql", calls[0])

    def test_failed_lookup_is_an_error_not_kept(self):
        # review of #168: exit 3 frees the row with the claim commit still the tip, and release cannot run again without a holder
        calls = []
        r, _ = self.release(prs="1", tip="", calls_out=calls)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("could not look up", r.stderr)
        self.assertNotIn("graphql", calls[0])

    def test_work_tip_is_not_rewound(self):
        calls = []
        r, _ = self.release(subject="feat(x): work (T-1)", prs="1", calls_out=calls)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertNotIn("graphql", calls[0])

    def test_missing_branch_is_fine(self):
        r, deleted = self.release(nobranch="1")
        self.assertEqual((r.returncode, deleted), (0, False), r.stderr)

    def test_usage(self):
        r = subprocess.run([CLAIM, "--release", "owner/repo"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
