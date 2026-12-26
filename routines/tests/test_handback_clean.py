#!/usr/bin/env python3
"""Tests for T-318: planner hand-backs and holderless claims save dirty worktrees to refs/wip/<task>/<UTC stamp>
and leave the worktree clean at the branch head, without touching worktrees held by live sessions.
No network, stdlib only. Usage: python3 routines/tests/test_handback_clean.py
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
BUILD_TASK = ROOT / "routines" / "bin" / "build-task"
TRACKER = ROOT / "routines" / "bin" / "tracker"

sys.path.insert(0, str(HERE))
from test_tracker_audit import AuditSandbox, ago, readf, row, sh, writef  # noqa: E402

WIP_REF_RE = re.compile(r"refs/wip/([A-Za-z0-9._-]+)/\d{8}T\d{6}Z(?:-\d+)?")
LINES = "".join(f"line {i}\n" for i in range(1, 21))


def load_build_task():
    loader = importlib.machinery.SourceFileLoader("build_task_mod", str(BUILD_TASK))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def write_exe(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class TestBackToPlannerClean(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.origin = self.d / "origin.git"
        self.repo = self.d / "repo"
        self.wt = self.d / "wt-t318"
        self.state_dir = self.d / "state"
        self.tracker_log = self.d / "tracker.jsonl"

        subprocess.run(["git", "init", "--bare", "-q", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        sh("git", "config", "user.email", "tester@example.invalid", cwd=self.repo)
        sh("git", "config", "user.name", "tester", cwd=self.repo)
        sh("git", "checkout", "-q", "-b", "main", cwd=self.repo)
        (self.repo / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
        (self.repo / "tracked.txt").write_text("base tracked\n", encoding="utf-8")
        (self.repo / "staged.txt").write_text("base staged\n", encoding="utf-8")
        (self.repo / "deleted.txt").write_text("base deleted\n", encoding="utf-8")
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-qm", "init", cwd=self.repo)
        sh("git", "remote", "add", "origin", str(self.origin), cwd=self.repo)
        sh("git", "push", "-q", "origin", "main", "HEAD:refs/heads/feat/t318-clean", cwd=self.repo)
        sh("git", "fetch", "-q", "origin", cwd=self.repo)
        sh("git", "worktree", "add", "-q", "--track", "-b", "feat/t318-clean", str(self.wt), "origin/feat/t318-clean", cwd=self.repo)
        self.head_before = sh("git", "rev-parse", "HEAD", cwd=self.wt)

        # Dirty the worktree: modified, staged, deleted, untracked, nested untracked, ignored.
        (self.wt / "tracked.txt").write_text("modified tracked\n", encoding="utf-8")
        (self.wt / "staged.txt").write_text("modified staged\n", encoding="utf-8")
        sh("git", "add", "staged.txt", cwd=self.wt)
        (self.wt / "deleted.txt").unlink()
        (self.wt / "untracked.txt").write_text("new untracked\n", encoding="utf-8")
        (self.wt / "sub").mkdir()
        (self.wt / "sub" / "nested.txt").write_text("nested untracked\n", encoding="utf-8")
        (self.wt / "ignored.log").write_text("keep ignored\n", encoding="utf-8")

        self.fake_tracker = write_exe(
            self.d / "fake-tracker",
            f"""#!/usr/bin/env python3
import json, sys
open({str(self.tracker_log)!r}, "a", encoding="utf-8").write(json.dumps(sys.argv[1:]) + "\\n")
""",
        )
        self.old_env = os.environ.copy()
        os.environ["TRACKER_BIN"] = str(self.fake_tracker)
        os.environ["BUILD_TASK_STATE_DIR"] = str(self.state_dir)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self.old_env)

    def test_back_to_planner_saves_wip_ref_cleans_worktree_and_notes_ref(self):
        self.assertTrue(sh("git", "status", "--porcelain", cwd=self.wt), "worktree must be dirty before")
        bt = load_build_task()
        st = {"task": "T-318", "project": "agent-setup", "worktree": str(self.wt), "branch": "feat/t318-clean", "shas": {}}
        # Pass sp representing a claimed build (pre-claim load_doc passes sp=None).
        with self.assertRaises(SystemExit) as ctx:
            bt.back_to_planner(False, "T-318", "agent-setup", "all models exhausted", Path("gate.log"), st, self.d / "build-task.json")
        self.assertEqual(ctx.exception.code, 5)

        # Worktree is clean at original branch head; ignored file stays.
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.wt), "")
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.wt), self.head_before)
        self.assertEqual(sh("git", "rev-parse", "refs/heads/feat/t318-clean", cwd=self.repo), self.head_before)
        self.assertEqual((self.wt / "ignored.log").read_text(encoding="utf-8"), "keep ignored\n")

        # Note names the local refs/wip/T-318/<UTC stamp> ref.
        calls = [json.loads(ln) for ln in self.tracker_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        note_calls = [c for c in calls if c and c[0] == "note"]
        self.assertEqual(len(note_calls), 1, calls)
        note_text = note_calls[0][2]
        m = WIP_REF_RE.search(note_text)
        self.assertIsNotNone(m, f"note must name refs/wip/T-318/<UTC stamp>: {note_text!r}")
        ref = m.group(0)
        self.assertEqual(m.group(1), "T-318")

        # Ref exists locally in main repo, holds all uncommitted changes, has HEAD as sole parent, never pushed.
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.repo), ref)
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.origin), "")
        self.assertEqual(sh("git", "rev-list", "--parents", "-n1", ref, cwd=self.repo).split()[1:], [self.head_before])
        self.assertEqual(sh("git", "show", f"{ref}:tracked.txt", cwd=self.repo), "modified tracked")
        self.assertEqual(sh("git", "show", f"{ref}:staged.txt", cwd=self.repo), "modified staged")
        self.assertEqual(sh("git", "show", f"{ref}:untracked.txt", cwd=self.repo), "new untracked")
        self.assertEqual(sh("git", "show", f"{ref}:sub/nested.txt", cwd=self.repo), "nested untracked")
        deleted_check = subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", f"{ref}:deleted.txt"], capture_output=True)
        self.assertNotEqual(deleted_check.returncode, 0, "deleted.txt must be deleted in the WIP commit")
        ignored_check = subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", f"{ref}:ignored.log"], capture_output=True)
        self.assertNotEqual(ignored_check.returncode, 0, "ignored.log must not be in the WIP commit")

    def test_back_to_planner_shadow_leaves_worktree_dirty(self):
        bt = load_build_task()
        st = {"task": "T-318", "project": "agent-setup", "worktree": str(self.wt), "branch": "feat/t318-clean", "shas": {}}
        with self.assertRaises(SystemExit) as ctx:
            bt.back_to_planner(True, "T-318", "agent-setup", "shadow test", Path("gate.log"), st, self.d / "build-task.json")
        self.assertEqual(ctx.exception.code, 5)
        self.assertTrue(sh("git", "status", "--porcelain", cwd=self.wt))
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.repo), "")

    def test_back_to_planner_skips_clean_when_pre_claim_or_held(self):
        bt = load_build_task()
        st = {"task": "T-318", "project": "agent-setup", "worktree": str(self.wt), "branch": "feat/t318-clean", "shas": {}}
        # 1) Pre-claim (sp=None, e.g. load_doc finding another live session's build-task.json): never touch worktree.
        with self.assertRaises(SystemExit) as ctx:
            bt.back_to_planner(False, "T-318", "agent-setup", "no Done when", Path("none"), st, None)
        self.assertEqual(ctx.exception.code, 5)
        self.assertTrue(sh("git", "status", "--porcelain", cwd=self.wt))
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.repo), "")

        # 2) Held by another live session (tracker release exits 5): never touch worktree.
        held_tracker = write_exe(
            self.d / "held-tracker",
            f"""#!/usr/bin/env python3
import json, sys
open({str(self.tracker_log)!r}, "a", encoding="utf-8").write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "release":
    sys.stderr.write("tracker: not your row: held by other:run:9\\n")
    sys.exit(5)
""",
        )
        os.environ["TRACKER_BIN"] = str(held_tracker)
        self.tracker_log.write_text("", encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx:
            bt.back_to_planner(False, "T-318", "agent-setup", "all models exhausted", Path("gate.log"), st, self.d / "build-task.json")
        self.assertEqual(ctx.exception.code, 5)
        self.assertTrue(sh("git", "status", "--porcelain", cwd=self.wt))
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.repo), "")
        calls = [json.loads(ln) for ln in self.tracker_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        note_calls = [c for c in calls if c and c[0] == "note"]
        self.assertEqual(len(note_calls), 1)
        self.assertNotIn("refs/wip/", note_calls[0][2])


class TestTrackerHandbackClean(AuditSandbox):
    def make_wt(self, task, br, mine, theirs, *, status="Building", holder="", updated=None, row_branch=None, dirty=True):
        writef(os.path.join(self.repo, "f.txt"), LINES)
        sh("git", "add", "f.txt", cwd=self.repo)
        sh("git", "commit", "-q", "--allow-empty", "-m", f"base {task}", cwd=self.repo)
        sh("git", "push", "-q", "origin", "HEAD:main", f"HEAD:refs/heads/{br}", cwd=self.repo)
        wt = os.path.join(self.d, f"wt-{task.lower()}")
        sh("git", "fetch", "-q", "origin", cwd=self.repo)
        sh("git", "worktree", "add", "-q", "--track", "-b", br, wt, f"origin/{br}", cwd=self.repo)
        if theirs is not None:
            writef(os.path.join(self.repo, "f.txt"), theirs)
            sh("git", "commit", "-qam", f"origin moved {task}", cwd=self.repo)
            sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{br}", cwd=self.repo)
        origin_sha = sh("git", "rev-parse", f"refs/heads/{br}", cwd=self.origin)
        if dirty:
            writef(os.path.join(wt, "f.txt"), mine)
            writef(os.path.join(wt, "new.txt"), f"new {task}\n")
        ref_entry = {"ref": f"refs/heads/{br}", "object": {"sha": origin_sha}}
        r = row(task, status=status, Holder=holder, Branch=br if row_branch is None else row_branch, Updated=updated if updated is not None else ago(10))
        return wt, origin_sha, ref_entry, r

    def no_identity_env(self):
        # Drop git user.name/user.email so old adopt_dirty's `git commit` aborts with exit 2.
        subprocess.run(["git", "-C", self.repo, "config", "--unset-all", "user.name"], capture_output=True)
        subprocess.run(["git", "-C", self.repo, "config", "--unset-all", "user.email"], capture_output=True)
        return {
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "",
            "GIT_AUTHOR_EMAIL": "",
            "GIT_COMMITTER_NAME": "",
            "GIT_COMMITTER_EMAIL": "",
        }

    def run_tracker_env(self, *args, env=None):
        full = dict(self.env)
        if env:
            full.update(env)
        return subprocess.run([sys.executable, str(TRACKER), *args], capture_output=True, text=True, env=full)

    def test_claim_holderless_dirty_conflicting_saves_wip_and_starts_from_origin(self):
        br = "feat/t9-clean"
        mine = LINES.replace("line 1\n", "mine\n")
        theirs = LINES.replace("line 1\n", "theirs\n")
        wt, _, ref_entry, r0 = self.make_wt("T-9", br, mine, theirs, holder="", updated=ago(10))
        writef(os.path.join(self.fake, "refs.json"), json.dumps([ref_entry]))
        self.put_csv([r0])

        r = self.run_tracker_env("claim", "T-9", "--project", "proj-a", env=self.no_identity_env())
        self.assertEqual(r.returncode, 0, f"claim failed (exit {r.returncode}): {r.stderr}")
        self.assertEqual(self.read_rows()["T-9"]["Status"], "Claimed")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt), "")
        self.assertTrue(readf(os.path.join(wt, "f.txt")).startswith("theirs\n"))
        self.assertFalse(os.path.exists(os.path.join(wt, "new.txt")))
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/heads/wip/", cwd=self.repo), "")

        refs = sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-9/", cwd=self.repo).splitlines()
        self.assertEqual(len(refs), 1, r.stderr)
        self.assertRegex(refs[0], r"^refs/wip/T-9/\d{8}T\d{6}Z$")
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.origin), "")
        self.assertTrue(sh("git", "show", f"{refs[0]}:f.txt", cwd=self.repo).startswith("mine\n"))
        self.assertEqual(sh("git", "show", f"{refs[0]}:new.txt", cwd=self.repo), "new T-9")

    def test_claim_holderless_dirty_nonconflicting_still_starts_from_origin(self):
        br = "feat/t10-clean"
        mine = LINES.replace("line 1\n", "mine\n")
        theirs = LINES.replace("line 20\n", "theirs\n")
        wt, _, ref_entry, r0 = self.make_wt("T-10", br, mine, theirs, holder="", updated=ago(10))
        writef(os.path.join(self.fake, "refs.json"), json.dumps([ref_entry]))
        self.put_csv([r0])

        r = self.run_tracker_env("claim", "T-10", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt), "")
        got = readf(os.path.join(wt, "f.txt"))
        self.assertTrue(got.startswith("line 1\n") and got.endswith("theirs\n"), got)
        self.assertFalse(os.path.exists(os.path.join(wt, "new.txt")))
        refs = sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-10/", cwd=self.repo).splitlines()
        self.assertEqual(len(refs), 1)
        self.assertTrue(sh("git", "show", f"{refs[0]}:f.txt", cwd=self.repo).startswith("mine\n"))
        self.assertEqual(sh("git", "show", f"{refs[0]}:new.txt", cwd=self.repo), "new T-10")

    def test_held_worktree_is_never_touched_by_claim_or_save_wip(self):
        br1, br2, br3 = "feat/t21-held", "feat/t22-exp", "feat/t23-orphan"
        mine = LINES.replace("line 1\n", "live-work\n")
        wt1, _, ref1, r1 = self.make_wt("T-21", br1, mine, None, holder="other:run:1", updated=ago(0.5))
        wt2, _, ref2, r2 = self.make_wt("T-22", br2, mine, None, holder="other:run:2", updated=ago(10))
        wt3, _, ref3, r3 = self.make_wt("T-23", br3, mine, None, holder="", updated=ago(0.5))
        writef(os.path.join(self.fake, "refs.json"), json.dumps([ref1, ref2, ref3]))
        self.put_csv([r1, r2, r3])

        # Live lease: claim exits 3, save-wip exits 3.
        self.assertEqual(self.run_tracker_env("claim", "T-21", "--project", "proj-a").returncode, 3)
        self.assertEqual(self.run_tracker_env("save-wip", "T-21", "--project", "proj-a").returncode, 3)
        # Expired lease with holder: save-wip must never touch it.
        self.assertEqual(self.run_tracker_env("save-wip", "T-22", "--project", "proj-a").returncode, 3)
        # Holderless within orphan grace (live lease): claim and save-wip refuse.
        self.assertEqual(self.run_tracker_env("claim", "T-23", "--project", "proj-a").returncode, 3)
        self.assertEqual(self.run_tracker_env("save-wip", "T-23", "--project", "proj-a").returncode, 3)

        for wt, task in ((wt1, "T-21"), (wt2, "T-22"), (wt3, "T-23")):
            self.assertTrue(readf(os.path.join(wt, "f.txt")).startswith("live-work\n"))
            self.assertEqual(readf(os.path.join(wt, "new.txt")), f"new {task}\n")
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.repo), "")

    def test_save_wip_batch_cleans_unheld_and_skips_held_and_clean(self):
        mine = LINES.replace("line 1\n", "dirty\n")
        wt1, _, ref1, r1 = self.make_wt("T-130", "feat/t130-a", mine, None, holder="", updated=ago(36))
        wt2, _, ref2, r2 = self.make_wt("T-174", "feat/t174-b", mine, None, holder="", updated=ago(36), row_branch="")
        wt3, _, ref3, r3 = self.make_wt("T-273", "feat/t273-c", mine, None, holder="", updated=ago(36), dirty=False)
        wt4, _, ref4, r4 = self.make_wt("T-292", "feat/t292-d", mine, None, holder="live:run:4", updated=ago(0.5))
        writef(os.path.join(self.fake, "refs.json"), json.dumps([ref1, ref2, ref3, ref4]))
        self.put_csv([r1, r2, r3, r4])

        r = self.run_tracker_env("save-wip", "T-130", "T-174", "T-273", "T-292", "--project", "proj-a")
        self.assertEqual(r.returncode, 3, f"expected 3 because T-292 is held: {r.stdout}\n{r.stderr}")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt1), "")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt2), "")
        self.assertEqual(sh("git", "status", "--porcelain", cwd=wt3), "")
        self.assertTrue(sh("git", "status", "--porcelain", cwd=wt4), "held T-292 must stay dirty")
        self.assertEqual(len(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-130/", cwd=self.repo).splitlines()), 1)
        self.assertEqual(len(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-174/", cwd=self.repo).splitlines()), 1)
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-273/", cwd=self.repo), "")
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-292/", cwd=self.repo), "")
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.origin), "")

    def test_save_wip_resets_unpushed_commits_so_worktree_is_not_held(self):
        # Match T-273 / T-292: local worktree is ahead of origin (and behind) with or without dirty files.
        mine = LINES.replace("line 1\n", "dirty\n")
        theirs = LINES.replace("line 20\n", "origin-moved\n")
        wt1, origin1, ref1, r1 = self.make_wt("T-273", "feat/t273-ahead-dirty", mine, theirs, holder="", updated=ago(36))
        wt2, origin2, ref2, r2 = self.make_wt("T-292", "feat/t292-ahead-clean", mine, theirs, holder="", updated=ago(36), dirty=False)
        for wt, msg in ((wt1, "local commit 1"), (wt2, "stale claim commit")):
            sh("git", "config", "user.email", "t@example.invalid", cwd=wt)
            sh("git", "config", "user.name", "t", cwd=wt)
            sh("git", "fetch", "-q", "origin", cwd=wt)
            sh("git", "commit", "-q", "--allow-empty", "-m", msg, cwd=wt)
        local1 = sh("git", "rev-parse", "HEAD", cwd=wt1)
        local2 = sh("git", "rev-parse", "HEAD", cwd=wt2)
        writef(os.path.join(self.fake, "refs.json"), json.dumps([ref1, ref2]))
        self.put_csv([r1, r2])

        r = self.run_tracker_env("save-wip", "T-273", "T-292", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, f"{r.stdout}\n{r.stderr}")

        for wt, origin_sha, task in ((wt1, origin1, "T-273"), (wt2, origin2, "T-292")):
            self.assertEqual(sh("git", "status", "--porcelain", cwd=wt), "", f"{task} must be clean")
            self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=wt), origin_sha, f"{task} must reset to origin")
            self.assertEqual(sh("git", "rev-list", "--count", "@{u}..HEAD", cwd=wt), "0", f"{task} must have 0 ahead")

        # Both unpushed commits and T-273's uncommitted edits are preserved under local refs/wip/<task>/<stamp>.
        w1 = sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-273/", cwd=self.repo).splitlines()
        w2 = sh("git", "for-each-ref", "--format=%(refname)", "refs/wip/T-292/", cwd=self.repo).splitlines()
        self.assertEqual(len(w1), 1, r.stdout)
        self.assertEqual(len(w2), 1, r.stdout)
        self.assertEqual(sh("git", "rev-list", "--parents", "-n1", w1[0], cwd=self.repo).split()[1:], [local1])
        self.assertTrue(sh("git", "show", f"{w1[0]}:f.txt", cwd=self.repo).startswith("dirty\n"))
        self.assertEqual(sh("git", "show", f"{w1[0]}:new.txt", cwd=self.repo), "new T-273")
        self.assertEqual(sh("git", "rev-parse", w2[0], cwd=self.repo), local2)
        self.assertEqual(sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.origin), "")

        # worktree-holds must report neither branch held.
        wh_path = str(ROOT / "routines" / "bin" / "worktree-holds")
        ld = importlib.machinery.SourceFileLoader("worktree_holds_test", wh_path)
        wh = importlib.util.module_from_spec(importlib.util.spec_from_loader(ld.name, ld))
        ld.exec_module(wh)
        self.assertEqual(wh.worktree_holds(self.repo), {})


if __name__ == "__main__":
    unittest.main()
