#!/usr/bin/env python3
"""Tests for routines/bin/review-pr and routines/tests/fixtures/review/*.
Replays recorded answers through a fake agent-run; no network, no real models.
Usage: python3 routines/tests/test_review_pr.py"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
REVIEW_PR = REPO / "routines" / "bin" / "review-pr"
TASK_DOC = REPO / "routines" / "bin" / "task-doc"
MODEL_FOR = REPO / "routines" / "bin" / "model-for"
FIXTURES = REPO / "routines" / "tests" / "fixtures" / "review"


def write_exe(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def build_fixture_repo(fixture_dir: Path, work_dir: Path) -> tuple[Path, str, str, Path, dict]:
    repo = work_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "tester")
    base_src = fixture_dir / "base"
    for item in base_src.rglob("*"):
        if item.is_file():
            rel = item.relative_to(base_src)
            dst = repo / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base_sha = git(repo, "rev-parse", "HEAD")

    patch_path = fixture_dir / "diff.patch"
    subprocess.run(["git", "-C", str(repo), "apply", str(patch_path)], check=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change")
    head_sha = git(repo, "rev-parse", "HEAD")

    doc_text = (fixture_dir / "doc.md").read_text(encoding="utf-8").replace("BASE_SHA", base_sha)
    doc_path = work_dir / "doc.md"
    doc_path.write_text(doc_text, encoding="utf-8")
    meta = json.loads((fixture_dir / "meta.json").read_text(encoding="utf-8"))
    return repo, base_sha, head_sha, doc_path, meta


class ReviewPrTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        self.bin = self.t / "bin"
        self.bin.mkdir()
        self.calls_log = self.t / "calls.jsonl"
        self.gh_log = self.t / "gh.jsonl"

    def make_fake_agent_run(self, responses: list[dict]) -> Path:
        resp_file = self.t / "agent_responses.json"
        resp_file.write_text(json.dumps(responses), encoding="utf-8")
        idx_file = self.t / "agent_idx.txt"
        idx_file.write_text("0", encoding="utf-8")
        script = write_exe(
            self.bin / "fake-agent-run",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, os, sys
                from pathlib import Path
                args = sys.argv[1:]
                opts = {{}}
                i = 0
                while i < len(args):
                    if args[i].startswith("--") and i + 1 < len(args):
                        opts[args[i][2:]] = args[i + 1]
                        i += 2
                    else:
                        i += 1
                brief_text = Path(opts["brief"]).read_text(encoding="utf-8") if "brief" in opts else ""
                with open({str(self.calls_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"args": args, "opts": opts, "brief": brief_text}}) + "\\n")
                idx_p = Path({str(idx_file)!r})
                idx = int(idx_p.read_text(encoding="utf-8"))
                idx_p.write_text(str(idx + 1), encoding="utf-8")
                resps = json.loads(Path({str(resp_file)!r}).read_text(encoding="utf-8"))
                r = resps[min(idx, len(resps) - 1)]
                out = {{
                    "status": r.get("status", "ok"),
                    "session_id": r.get("session_id", "sess-rev-1"),
                    "model": opts.get("model", "gemini-4-neon-high"),
                    "tokens": r.get("tokens", {{"in": 100, "out": 40, "cached": 10}}),
                    "seconds": r.get("seconds", 1.5),
                    "text": r.get("text", ""),
                    "reset_at": r.get("reset_at"),
                    "error": r.get("error"),
                }}
                print(json.dumps(out))
                sys.exit(0 if out["status"] == "ok" else 1)
            """),
        )
        return script

    def make_fake_gh(self, pr_head: str) -> Path:
        return write_exe(
            self.bin / "fake-gh",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, sys
                args = sys.argv[1:]
                with open({str(self.gh_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                if len(args) >= 2 and args[0] == "pr" and args[1] == "view":
                    print(json.dumps({{"headRefOid": {pr_head!r}}}))
                    sys.exit(0)
                print(json.dumps({{"ok": True}}))
                sys.exit(0)
            """),
        )

    def run_review(self, *args, agent_run=None, model_for=None, gh=None, extra_env=None):
        env = os.environ.copy()
        env["TASK_DOC_BIN"] = str(TASK_DOC)
        env["MODEL_FOR_BIN"] = str(model_for or MODEL_FOR)
        if agent_run:
            env["AGENT_RUN_BIN"] = str(agent_run)
        if gh:
            env["GH_BIN"] = str(gh)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["python3", str(REVIEW_PR), *args],
            env=env,
            capture_output=True,
            text=True,
        )

    def read_jsonl(self, path: Path) -> list:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def parse_json_stdout(self, proc: subprocess.CompletedProcess) -> dict:
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, f"expected 1 JSON line, got stdout={proc.stdout!r} stderr={proc.stderr!r}")
        data = json.loads(lines[0])
        for k in ("verdict", "sha", "model", "lines", "findings", "live_checks", "seconds", "tokens"):
            self.assertIn(k, data)
        return data

    def test_six_fixtures_replay(self):
        dirs = sorted(p for p in FIXTURES.iterdir() if p.is_dir())
        self.assertEqual(len(dirs), 6, f"expected 6 fixtures in {FIXTURES}, found {len(dirs)}")
        expected_rc = {"pass": 0, "fail": 1, "unusable": 3}
        for fdir in dirs:
            with self.subTest(fixture=fdir.name):
                case_tmp = self.t / f"case-{fdir.name}"
                case_tmp.mkdir()
                repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(fdir, case_tmp)
                chk = subprocess.run(
                    ["python3", str(TASK_DOC), "check", str(doc_path), "--repo", str(repo)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(chk.returncode, 0, f"fixture {fdir.name} doc failed task-doc check: {chk.stdout} {chk.stderr}")

                ans_text = (fdir / "answer.json").read_text(encoding="utf-8")
                agent = self.make_fake_agent_run([{"text": ans_text}, {"text": ans_text}])
                p = self.run_review(
                    "--dir", str(repo),
                    "--base", base_sha,
                    "--doc", str(doc_path),
                    "--built-by", meta["built_by"],
                    "--risk", meta["risk"],
                    agent_run=agent,
                )
                self.assertEqual(p.returncode, expected_rc[meta["expected_verdict"]], f"{fdir.name}: {p.stdout} {p.stderr}")
                out = self.parse_json_stdout(p)
                self.assertEqual(out["verdict"], meta["expected_verdict"])
                self.assertEqual(out["sha"], head_sha)

    def test_dirty_worktree_exits_2(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "dirty")
        (repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": "{}"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.read_jsonl(self.calls_log), [])

    def test_refuses_same_model_as_builder(self):
        repo, base_sha, _head, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "same-model")
        fake_mf = write_exe(
            self.bin / "fake-model-for",
            textwrap.dedent("""\
                #!/usr/bin/env python3
                import json
                print(json.dumps({"step": "review", "harness": "agy", "model": "gemini-4-neon-high", "effort": None, "next": None}))
            """),
        )
        agent = self.make_fake_agent_run([{"text": "{}"}])
        p = self.run_review(
            "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path),
            "--built-by", "gemini-4-neon-high",
            model_for=fake_mf, agent_run=agent,
        )
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.read_jsonl(self.calls_log), [])

    def test_throwaway_worktree_and_brief_contents(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "wt")
        gate_log = self.t / "gate.log"
        gate_log.write_text("$ make test\n" + "".join(f"NOISE_{i}_END\n" for i in range(200)) + "GATE_MARKER_OK: 2 tests passed\n", encoding="utf-8")
        ans_text = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": ans_text}])
        p = self.run_review(
            "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path),
            "--built-by", meta["built_by"], "--gate-log", str(gate_log),
            agent_run=agent,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = self.read_jsonl(self.calls_log)
        self.assertEqual(len(calls), 1)
        opts = calls[0]["opts"]
        self.assertEqual(opts["role"], "reviewer")
        self.assertNotEqual(Path(opts["dir"]).resolve(), repo.resolve())
        self.assertFalse(Path(opts["dir"]).exists(), "throwaway worktree must be cleaned up")
        brief = calls[0]["brief"]
        self.assertIn("data", brief.lower())
        self.assertIn("instruction", brief.lower())
        self.assertIn("GATE_MARKER_OK", brief)
        self.assertIn("$ make test", brief)
        self.assertNotIn("NOISE_100_END", brief, "the reviewer gets the result, not the whole log")
        self.assertIn("def divide(a, b):", brief)
        self.assertIn("D1", brief)
        self.assertIn("R1", brief)
        self.assertIn("C1", brief)
        # Ensure original repo worktree list only has repo itself
        wt_list = git(repo, "worktree", "list", "--porcelain")
        self.assertEqual(wt_list.count("worktree "), 1)

    def test_retry_once_on_bad_json_or_missing_id(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "retry-ok")
        good_ans = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([
            {"text": "not json at all", "session_id": "sess-99", "tokens": {"in": 50, "out": 10, "cached": 5}, "seconds": 1.0},
            {"text": good_ans, "session_id": "sess-99", "tokens": {"in": 60, "out": 20, "cached": 5}, "seconds": 2.0},
        ])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "pass")
        self.assertEqual(out["tokens"], {"in": 110, "out": 30, "cached": 10})
        self.assertAlmostEqual(out["seconds"], 3.0, places=2)
        calls = self.read_jsonl(self.calls_log)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["opts"].get("resume"), "sess-99")
        self.assertIn("JSON", calls[1]["brief"])

    def test_missing_and_unknown_id_become_unusable_after_retry(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "bad-ids")
        bad = json.dumps({"lines": [{"id": "D1", "status": "met", "evidence": "calc.py:5"}, {"id": "X9", "status": "met", "evidence": "calc.py:5"}], "findings": []})
        agent = self.make_fake_agent_run([{"text": bad, "session_id": "s1"}, {"text": bad, "session_id": "s1"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 3)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "unusable")
        calls = self.read_jsonl(self.calls_log)
        self.assertEqual(len(calls), 2)
        self.assertIn("X9", calls[1]["brief"])

    def test_a_reviewer_that_cannot_start_hands_over_to_the_next(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "nostart")
        good = json.dumps({"lines": [{"id": i, "status": "met", "evidence": "calc.py:5"} for i in ("D1", "D2", "R1", "C1")], "findings": []})
        agent = self.make_fake_agent_run([{"status": "error", "session_id": "", "error": "agy-guard is not installed"}, {"text": good}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        models = [c["opts"]["model"] for c in self.read_jsonl(self.calls_log)]
        self.assertEqual(len(set(models)), 2, models)

    def test_met_without_a_real_file_is_unusable_and_fences_are_accepted(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "ev")
        def ans(ev):
            return json.dumps({"lines": [{"id": i, "status": "met", "evidence": ev} for i in ("D1", "D2", "R1", "C1")], "findings": []})
        agent = self.make_fake_agent_run([{"text": ans("looks correct to me"), "session_id": "s1"}, {"text": "```json\n" + ans("calc.py:1") + "\n```", "session_id": "s1"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("names no file", self.read_jsonl(self.calls_log)[1]["brief"])

    def test_real_path_not_proven_allowed_as_live_check_other_fails(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "live")
        # D2 starts with "Real path:"; not_proven on D2 should pass and populate live_checks
        ans_live = json.dumps({
            "lines": [
                {"id": "D1", "status": "met", "evidence": "calc.py:5"},
                {"id": "D2", "status": "not_proven", "evidence": "needs staging run"},
                {"id": "R1", "status": "met", "evidence": "calc.py:6"},
                {"id": "C1", "status": "met", "evidence": "calc.py:1"},
            ],
            "findings": [{"severity": "minor", "file": "calc.py", "line": 5, "problem": "docstring", "scenario": "none"}],
        })
        agent = self.make_fake_agent_run([{"text": ans_live}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "pass")
        self.assertEqual(len(out["live_checks"]), 1)
        self.assertIn("Real path:", out["live_checks"][0])

        # not_proven on D1 (NOT starting with "Real path:") must FAIL
        ans_fail = json.dumps({
            "lines": [
                {"id": "D1", "status": "not_proven", "evidence": "unclear"},
                {"id": "D2", "status": "met", "evidence": "python3 test_calc.py"},
                {"id": "R1", "status": "met", "evidence": "calc.py:6"},
                {"id": "C1", "status": "met", "evidence": "calc.py:1"},
            ],
            "findings": [],
        })
        agent2 = self.make_fake_agent_run([{"text": ans_fail}])
        p2 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent2)
        self.assertEqual(p2.returncode, 1)
        out2 = self.parse_json_stdout(p2)
        self.assertEqual(out2["verdict"], "fail")

    def test_post_approve_and_changes_and_stale_sha(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "post")
        ans_text = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": ans_text}])
        gh = self.make_fake_gh(head_sha)
        p = self.run_review(
            "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path),
            "--built-by", meta["built_by"], "--pr", "17", "--repo", "acme/demo", "--post",
            agent_run=agent, gh=gh,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        gh_calls = self.read_jsonl(self.gh_log)
        self.assertEqual(len(gh_calls), 3)
        self.assertEqual(gh_calls[0][:2], ["pr", "view"])
        self.assertEqual(gh_calls[1][:2], ["pr", "comment"])
        comment_body = gh_calls[1][gh_calls[1].index("--body") + 1]
        self.assertTrue(comment_body.startswith(f"Review: APPROVE {head_sha}"))
        self.assertIn("D1", comment_body)
        self.assertEqual(gh_calls[2][:2], ["api", f"repos/acme/demo/statuses/{head_sha}"])
        self.assertIn("state=success", " ".join(gh_calls[2]))
        self.assertIn("context=routine/review", " ".join(gh_calls[2]))

        # Stale PR head -> exit 4, nothing posted
        self.gh_log.unlink()
        gh_stale = self.make_fake_gh("0" * 40)
        agent2 = self.make_fake_agent_run([{"text": ans_text}])
        p2 = self.run_review(
            "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path),
            "--built-by", meta["built_by"], "--pr", "17", "--repo", "acme/demo", "--post",
            agent_run=agent2, gh=gh_stale,
        )
        self.assertEqual(p2.returncode, 4)
        gh_calls2 = self.read_jsonl(self.gh_log)
        self.assertEqual(len(gh_calls2), 1, f"nothing should be posted on stale sha, got {gh_calls2}")

    def test_post_from_result_rejects_different_tree(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "post-tree")
        ans_text = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": ans_text}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0)
        res_file = self.t / "saved_review.json"
        res_file.write_text(p.stdout, encoding="utf-8")

        # Make a new commit changing the tree
        (repo / "calc.py").write_text("def add(a, b): return a + b + 1\n", encoding="utf-8")
        git(repo, "add", "calc.py")
        git(repo, "commit", "-qm", "mutate tree")
        new_head = git(repo, "rev-parse", "HEAD")

        gh = self.make_fake_gh(new_head)
        p2 = self.run_review(
            "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path),
            "--built-by", meta["built_by"], "--pr", "17", "--repo", "acme/demo",
            "--post", "--result", str(res_file),
            agent_run=agent, gh=gh,
        )
        self.assertEqual(p2.returncode, 4, f"different tree must not be posted: {p2.stdout} {p2.stderr}")
        self.assertEqual(self.read_jsonl(self.gh_log), [])


if __name__ == "__main__":
    unittest.main()
