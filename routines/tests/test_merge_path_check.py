#!/usr/bin/env python3
"""routines/bin/merge-path-check against a fake gh, fake ledger and fake runs. No network.
Usage: python3 routines/tests/test_merge_path_check.py"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "bin" / "merge-path-check"


class MergePathCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        (t / "bin").mkdir()
        (t / "cache").mkdir()
        # fake gh: answers open or merged PR lists from JSON files, or exits with $GH_RC
        gh = t / "bin" / "gh"
        gh.write_text(
            '#!/bin/bash\n'
            'echo "$*" >>"$FAKE_GH_LOG"\n'
            '[ -z "${FAKE_GH_RC:-}" ] || exit "$FAKE_GH_RC"\n'
            'if echo "$*" | grep -q -- "--state merged"; then\n'
            '  cat "$FAKE_MERGED_JSON"\n'
            'else\n'
            '  cat "$FAKE_OPEN_JSON"\n'
            'fi\n'
        )
        gh.chmod(0o755)
        # fake runs: records every `runs add` call into $FAKE_RUNS_LOG
        runs = t / "bin" / "runs"
        runs.write_text('#!/bin/bash\necho "$*" >>"$FAKE_RUNS_LOG"\n')
        runs.chmod(0o755)
        (t / "open.json").write_text("[]")
        (t / "merged.json").write_text("[]")
        (t / "runs.jsonl").write_text("")
        self.env = dict(
            os.environ,
            PATH=f"{t / 'bin'}:{os.environ['PATH']}",
            RUNS_FILE=str(t / "runs.jsonl"),
            MERGE_PATH_GH=str(gh),
            MERGE_PATH_CACHE_DIR=str(t / "cache"),
            MERGE_PATH_NOW="2026-12-16T10:00:00Z",  # Wednesday 15:30 IST
            FAKE_OPEN_JSON=str(t / "open.json"),
            FAKE_MERGED_JSON=str(t / "merged.json"),
            FAKE_GH_LOG=str(t / "gh.log"),
            FAKE_RUNS_LOG=str(t / "runs.log"),
        )

    def set_open(self, *branches, drafts=()):
        prs = [{"number": i + 1, "headRefName": b, "isDraft": b in drafts} for i, b in enumerate(branches)]
        (self.t / "open.json").write_text(json.dumps(prs))

    def set_merged(self, *times):
        (self.t / "merged.json").write_text(json.dumps([{"mergedAt": s} for s in times]))

    def set_ledger(self, *rows):
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def run_check(self, *extra, env=None):
        e = dict(self.env, **(env or {}))
        return subprocess.run(
            ["python3", str(CHECK), "--routine", "bh-client", "--repo", "o/bh-client", *extra],
            env=e,
            capture_output=True,
            text=True,
        )

    def runs_log(self):
        p = self.t / "runs.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_four_task_prs_ok(self):
        self.set_open("feat/t1-a", "fix/t2-b", "chore/t3-c", "refactor/t4-d")
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")
        self.assertEqual(self.runs_log(), [])

    def test_five_task_prs_refused_and_ledgered_once_per_hour(self):
        self.set_open("feat/t1-a", "fix/t2-b", "chore/t3-c", "feat/t4-d", "feat/t5-e")
        p = self.run_check("--project", "bh")
        self.assertEqual(p.returncode, 2, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "5 open PRs wait to merge")
        self.assertEqual(len(self.runs_log()), 1)
        self.assertIn("--routine bh-client", self.runs_log()[0])
        self.assertIn("--project bh", self.runs_log()[0])
        self.assertIn("--result blocked:merge-path", self.runs_log()[0])
        self.assertIn("5 open PRs wait to merge", self.runs_log()[0])
        # second call in the same UTC hour writes no second ledger row
        p2 = self.run_check("--project", "bh")
        self.assertEqual(p2.returncode, 2)
        self.assertEqual(len(self.runs_log()), 1)
        # next UTC hour writes a new row
        p3 = self.run_check("--project", "bh", env={"MERGE_PATH_NOW": "2026-12-16T11:00:00Z"})
        self.assertEqual(p3.returncode, 2)
        self.assertEqual(len(self.runs_log()), 2)

    def test_draft_prs_not_counted_toward_cap(self):
        branches = ["feat/t1-a", "fix/t2-b", "chore/t3-c", "refactor/t4-d", "feat/t5-e"]
        self.set_open(*branches, drafts=("refactor/t4-d", "feat/t5-e"))  # 3 ready + 2 drafts: under the cap of 5
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.set_open(*branches, "feat/t6-f", "feat/t7-g", drafts=("refactor/t4-d", "feat/t5-e"))  # 5 ready: refused
        p = self.run_check(env={"MERGE_PATH_MAX": "5"})
        self.assertEqual(p.returncode, 2, p.stderr + p.stdout)
        self.assertIn("5 open PRs wait", p.stdout)

    def test_dry_run_writes_no_ledger_row_or_marker(self):
        self.set_open("feat/t1-a", "feat/t2-b", "feat/t3-c", "feat/t4-d", "feat/t5-e")
        p = self.run_check("--dry-run")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout.strip(), "5 open PRs wait to merge")
        self.assertEqual(self.runs_log(), [])
        self.assertEqual(list((self.t / "cache").iterdir()), [])

    def test_merge_path_max_env_override(self):
        self.set_open("feat/t1-a", "feat/t2-b")
        p = self.run_check(env={"MERGE_PATH_MAX": "2"})
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout.strip(), "2 open PRs wait to merge")

    def test_non_task_branches_not_counted(self):
        self.set_open(
            "feat/t1-a",
            "feat/t2-b",
            "feat/t3-c",
            "feat/t4-d",
            "dependabot/npm_and_yarn/lodash",
            "chore/release",
            "main",
            "feat/not-a-task",
            "promote/beta-to-main",
            "Feat/t9-upper",
        )
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")

    def test_billing_blocked_run_refused(self):
        self.set_ledger({
            "run": "r1",
            "routine": "bh-client",
            "end": "2026-12-16T08:00:00Z",
            "result": "blocked:needs-you",
            "why": "GitHub Actions billing failed (spending limit reached)",
        })
        p = self.run_check()
        self.assertEqual(p.returncode, 2, p.stderr + p.stdout)
        self.assertIn("billing", p.stdout.lower())
        self.assertEqual(len(self.runs_log()), 1)

    def test_other_merge_path_phrases_refused(self):
        for why in (
            "Vercel seat check blocks merge",
            "PR can't merge until checks pass",
            "branch protection cannot merge",
            "required check ci-build cannot pass",
            # real ledger lines, 2026-12-10..19
            "4 PRs stuck on Vercel check; need seat or T-96 landed",
            "30 client PRs + #194 stuck on Vercel check; no merges",
            "nothing shipped; GitHub payment failed, 3 PRs stuck on checks",
        ):
            with self.subTest(why=why):
                self.set_ledger({
                    "run": "r1",
                    "routine": "bh-client",
                    "end": "2026-12-16T09:00:00Z",
                    "result": "blocked:access",
                    "why": why,
                })
                p = self.run_check("--dry-run")
                self.assertEqual(p.returncode, 2, f"{why}: {p.stdout} {p.stderr}")

    def test_other_blocks_do_not_hold(self):
        for why in ("#117 ready to merge; 3 question cards await answers", "T-652 stuck: which refund text?"):
            with self.subTest(why=why):
                self.set_ledger({"run": "r1", "routine": "bh-client", "end": "2026-12-16T09:00:00Z", "result": "blocked:needs-you", "why": why})
                self.assertEqual(self.run_check("--dry-run").returncode, 0)

    def test_cleared_by_later_merge(self):
        self.set_ledger({
            "run": "r1",
            "routine": "bh-client",
            "end": "2026-12-16T08:00:00Z",
            "result": "blocked:needs-you",
            "why": "GitHub billing spending limit blocks merge",
        })
        # merge before the run ended does not clear it
        self.set_merged("2026-12-16T07:59:59Z")
        self.assertEqual(self.run_check("--dry-run").returncode, 2)
        # merge after the run ended clears it
        self.set_merged("2026-12-16T08:30:00Z")
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")

    def test_cleared_after_24_hours(self):
        self.set_ledger({
            "run": "r1",
            "routine": "bh-client",
            "end": "2026-12-15T10:00:00Z",  # exactly 24 h ago
            "result": "blocked:needs-you",
            "why": "GitHub billing failed",
        })
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")

    def test_ignores_own_and_non_real_rows_and_open_rows(self):
        self.set_ledger(
            {
                "run": "real-ok",
                "routine": "bh-client",
                "end": "2026-12-16T07:00:00Z",
                "result": "merged",
                "why": None,
            },
            {
                "run": "mp",
                "routine": "bh-client",
                "end": "2026-12-16T09:00:00Z",
                "result": "blocked:merge-path",
                "why": "GitHub billing blocks merge",
            },
            {
                "run": "gh",
                "routine": "bh-client",
                "end": "2026-12-16T09:10:00Z",
                "result": "blocked:github",
                "why": "email_unverified",
            },
            {
                "run": "id",
                "routine": "bh-client",
                "end": "2026-12-16T09:20:00Z",
                "result": "idle",
                "why": "precheck: no work",
            },
            {
                "run": "open",
                "routine": "bh-client",
                "end": None,
                "result": "blocked:needs-you",
                "why": "GitHub billing blocks merge",
            },
            {
                "run": "other",
                "routine": "other-routine",
                "end": "2026-12-16T09:30:00Z",
                "result": "blocked:needs-you",
                "why": "GitHub billing blocks merge",
            },
        )
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")

    def test_ci_hours_weekend_refused_when_pr_open(self):
        # 2026-12-19 is Saturday
        self.set_open("feat/t1-a")
        p = self.run_check(env={"CI_HOURS": "Mon-Fri 09:00-18:00 Asia/Kolkata", "MERGE_PATH_NOW": "2026-12-19T06:00:00Z"})
        self.assertEqual(p.returncode, 2, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "checks run Mon-Fri 09:00-18:00 Asia/Kolkata and 1 PR waits")
        # 0 open PRs on weekend is ok
        self.set_open()
        p2 = self.run_check(env={"CI_HOURS": "Mon-Fri 09:00-18:00 Asia/Kolkata", "MERGE_PATH_NOW": "2026-12-19T06:00:00Z"})
        self.assertEqual(p2.returncode, 0)

    def test_ci_hours_weekday_inside_ok_outside_refused(self):
        self.set_open("feat/t1-a", "feat/t2-b")
        # Wed 2026-12-16 09:00 IST = 03:30 UTC (inside)
        p_in = self.run_check(env={"CI_HOURS": "Mon-Fri 09:00-18:00 Asia/Kolkata", "MERGE_PATH_NOW": "2026-12-16T03:30:00Z"})
        self.assertEqual(p_in.returncode, 0, p_in.stderr + p_in.stdout)
        # Wed 2026-12-16 18:00 IST = 12:30 UTC (outside)
        p_out = self.run_check(env={"CI_HOURS": "Mon-Fri 09:00-18:00 Asia/Kolkata", "MERGE_PATH_NOW": "2026-12-16T12:30:00Z"})
        self.assertEqual(p_out.returncode, 2)
        self.assertEqual(p_out.stdout.strip(), "checks run Mon-Fri 09:00-18:00 Asia/Kolkata and 2 PRs wait")

    def test_malformed_ci_hours_ignored_with_stderr(self):
        self.set_open("feat/t1-a")
        p = self.run_check(env={"CI_HOURS": "not-a-schedule"})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")
        self.assertIn("CI_HOURS", p.stderr)

    def test_gh_failing_starts_as_before(self):
        self.set_open("feat/t1-a", "feat/t2-b", "feat/t3-c", "feat/t4-d", "feat/t5-e")
        p = self.run_check(env={"FAKE_GH_RC": "1"})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")
        self.assertTrue(p.stderr.strip())
        self.assertEqual(self.runs_log(), [])

    def test_unreadable_ledger_starts_as_before(self):
        # passing a directory as RUNS_FILE triggers an OSError when reading
        p = self.run_check(env={"RUNS_FILE": str(self.t / "cache")})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(p.stdout.strip(), "ok")
        self.assertTrue(p.stderr.strip())


if __name__ == "__main__":
    unittest.main()
