#!/usr/bin/env python3
"""Tests for routines/bin/review-pr and routines/tests/fixtures/review/*.
Replays recorded answers through a fake agent-run; no network, no real models.
Usage: python3 routines/tests/test_review_pr.py"""
import importlib.machinery
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
REVIEW_PR = REPO / "routines" / "bin" / "review-pr"
RUNS = REPO / "routines" / "bin" / "runs"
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

    def make_fake_sandbox(self) -> Path:
        """Stands in for `sudo -n sandbox-run`: logs its arguments, then runs the command after `--`."""
        return write_exe(
            self.bin / "fake-sandbox-run",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, os, sys
                args = sys.argv[1:]
                with open({str(self.t / "sandbox.jsonl")!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                i = args.index("--")
                env = {{k: v for k, v in os.environ.items() if k != "TMPDIR"}}  # like the real one: it sets its own environment
                os.execvpe(args[i + 1], args[i + 1:], env)
            """),
        )

    def make_fake_accounts(self, names: list, name: str = "fake-agent-accounts") -> Path:
        return write_exe(
            self.bin / name,
            "#!/bin/sh\n" + "".join(f"echo {n}\n" for n in names),
        )

    def make_fake_quota(self, left: dict, rc: int = 0, name: str = "fake-agent-quota") -> Path:
        """agent-quota: `left` maps a user to its remaining percent in both groups (default 80); asked users are logged."""
        return write_exe(self.bin / name, textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, sys
            user = sys.argv[sys.argv.index("--user") + 1]
            with open({str(self.t / "quota.txt")!r}, "a") as fh:
                fh.write(user + "\\n")
            if {rc}:
                sys.exit({rc})
            left = {left!r}.get(user, 80)
            g = {{"weekly": left, "five_hour": left}}
            print(json.dumps({{"state": "ok", "groups": {{"gemini": g, "claude": g}}}}))
        """))

    def make_fake_gh(self, pr_head: str, body: str = "") -> Path:
        return write_exe(
            self.bin / "fake-gh",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, os, sys
                args = sys.argv[1:]
                if args and "/check-runs" in args[-1]:  # the CI lookup is not part of what these tests count
                    print(json.dumps({{"check_runs": json.loads(os.environ.get("REVIEW_CI") or "[]")}}))
                    sys.exit(0)
                if args[:2] == ["pr", "view"] and args[-1] == "body":  # nor is the lookup of the task the PR names
                    print(json.dumps({{"body": {body!r}}}))
                    sys.exit(0)
                with open({str(self.gh_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                if len(args) >= 2 and args[0] == "pr" and args[1] == "view":
                    print(json.dumps({{"headRefOid": {pr_head!r}, "body": {body!r}}}))
                    sys.exit(0)
                print(json.dumps({{"ok": True}}))
                sys.exit(0)
            """),
        )

    def run_review(self, *args, agent_run=None, model_for=None, gh=None, extra_env=None):
        env = os.environ.copy()
        env["TASK_DOC_BIN"] = str(TASK_DOC)
        env["MODEL_FOR_BIN"] = str(model_for or MODEL_FOR)
        env["RUNS_BIN"] = str(RUNS)
        env["RUNS_FILE"] = str(self.t / "runs.jsonl")
        env["REVIEW_PR_STATE_DIR"] = str(self.t / "review-state")
        env["REVIEW_PR_VERDICT_DIR"] = tempfile.mkdtemp(prefix="verdicts-", dir=self.t)  # a fresh one per run: T-310 tests share one on purpose
        env["TRACKER_BIN"] = str(write_exe(self.bin / "tracker-default", "#!/usr/bin/env python3\nimport json, pathlib\n"
                                           f"f = pathlib.Path({str(self.t / 'card.txt')!r})\n"
                                           "print(json.dumps({'columns': [['Acceptance criteria', f.read_text() if f.exists() else 'x']]}))\n"))
        env.pop("MODEL_FOR_HARNESS", None)
        env["SANDBOX_RUN_BIN"] = str(self.make_fake_sandbox())
        env["AGENT_ACCOUNTS_BIN"] = str(self.make_fake_accounts(["agy-1", "agy-2"]))
        env["AGENT_QUOTA_BIN"] = str(self.make_fake_quota({}))
        env["REVIEW_PR_TMP_ROOT"] = str(self.t / "wtroot")
        conf = self.t / "lane-confs"
        conf.mkdir(exist_ok=True)
        (conf / "demo.conf").write_text("CODE_REPO=acme/demo\nRUNNER=build-task\n", encoding="utf-8")
        env["PR_INTAKE_CONF_DIR"] = str(conf)
        routing = json.loads((REPO / "lib" / "routing.json").read_text(encoding="utf-8"))
        routing["harness_allowed"]["acme/demo"] = ["agy", "claude"]   # the fixture repo is one of ours
        (self.t / "routing.json").write_text(json.dumps(routing), encoding="utf-8")
        env["MODEL_FOR_ROUTING"] = str(self.t / "routing.json")
        env["ROUTINE_SWITCH_BIN"] = str(write_exe(self.bin / "rsw-default", "#!/bin/sh\necho build-task\n"))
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

    def test_refuses_a_reviewer_that_matches_any_of_several_builders(self):
        repo, base_sha, _head, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "mixed")
        fake_mf = write_exe(self.bin / "fake-model-for-mixed", """#!/usr/bin/env python3
import importlib.machinery
import json
print(json.dumps({"step": "review", "harness": "agy", "model": "gemini-4-neon-high", "effort": None, "next": None}))
""")
        for built_by in ("gemini-4-neon-high,sonnet", "gemini-helium-high,sonnet"):  # same model, then same family
            with self.subTest(built_by=built_by):
                p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", built_by,
                                    model_for=fake_mf, agent_run=self.make_fake_agent_run([{"text": "{}"}]))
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

    def ledger_rows(self):
        return [r for r in self.read_jsonl(self.t / "runs.jsonl") if r.get("step") == "review"]

    def test_every_model_call_of_a_review_writes_one_review_row(self):  # T-306
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "ledger-retry")
        good_ans = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([
            {"text": "not json at all", "session_id": "sess-98", "tokens": {"in": 50, "out": 10, "cached": 5}, "seconds": 1.0},
            {"text": good_ans, "session_id": "sess-98", "tokens": {"in": 60, "out": 20, "cached": 5, "cache_write": 40, "cache_write_5m": 30}, "seconds": 2.0},
        ])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                            "--project", "demo", "--task", "T-101", agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = self.ledger_rows()
        self.assertEqual(len(rows), len(self.read_jsonl(self.calls_log)), rows)  # the ledger and the calls agree
        self.assertEqual([(r["project"], r["task"], r["verdict"], r.get("result")) for r in rows],
                         [("demo", "T-101", "fail", "unusable"), ("demo", "T-101", "pass", None)])
        self.assertEqual(rows[0]["tokens_in"], 50)
        self.assertEqual([(r.get("tokens_cache_write"), r.get("tokens_cache_write_5m")) for r in rows], [(None, None), (40, 30)])  # T-363

    def test_a_reviewer_that_could_not_start_is_a_row_and_the_next_one_is_another(self):  # T-306
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "ledger-limit")
        good_ans = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"status": "limit", "session_id": "", "text": ""}, {"text": good_ans}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                            "--project", "demo", "--task", "T-101", agent_run=agent)
        rows, calls = self.ledger_rows(), self.read_jsonl(self.calls_log)
        self.assertEqual(len(rows), len(calls), p.stdout + p.stderr)
        self.assertEqual(rows[0].get("result"), "limit")
        self.assertEqual(rows[0]["verdict"], "fail")

    def ledger_review(self, name, *flags, seed=(), card="Problem: x", **kw):
        """One passing review of the clean fixture, with `seed` rows in the ledger and `card` as the card's text."""
        repo, base_sha, head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        rows = [{"run": f"s{i}", "start": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60 * mins)), "step": "review", "verdict": "fail", **r}
                for i, (mins, r) in enumerate(seed)]
        with open(self.t / "runs.jsonl", "a", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)
        (self.t / "card.txt").write_text(card, encoding="utf-8")
        before = len(self.read_jsonl(self.calls_log))
        agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], *flags, agent_run=agent, **kw)
        return p, len(self.read_jsonl(self.calls_log)) - before

    CARD = ("--project", "demo", "--task", "T-101")
    CARD_ROW = {"project": "demo", "task": "T-101"}

    def test_a_review_that_names_no_card_still_writes_a_row(self):  # T-306: about 200 reviews in 54 h were not in the ledger
        gh = self.make_fake_gh("0" * 40, body="Closes T-7\n\nWhat changed")
        p, _ = self.ledger_review("pr", "--pr", "9", "--repo", "acme/demo", gh=gh)
        self.assertEqual(p.returncode, 0, p.stderr)
        p, _ = self.ledger_review("bare")
        self.assertEqual(p.returncode, 0, p.stderr)
        p, _ = self.ledger_review("off", "--no-ledger")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([(r["project"], r.get("task"), r.get("pr")) for r in self.ledger_rows()],
                         [("demo", "T-7", "https://github.com/acme/demo/pull/9"), ("repo", None, None)])

    def test_no_model_is_called_once_a_card_has_four_failed_reviews(self):  # T-306
        three = [(60, self.CARD_ROW)] * 3 + [(60, {**self.CARD_ROW, "result": "limit"}), (60, {"project": "other", "task": "T-101"})]
        p, calls = self.ledger_review("three", *self.CARD, seed=three)
        self.assertEqual((p.returncode, calls), (0, 1), p.stderr)  # a call that gave no verdict, or another project's T-101, does not count
        p, calls = self.ledger_review("four", *self.CARD, seed=[(50, self.CARD_ROW)])
        self.assertEqual((p.returncode, calls), (5, 0), p.stdout + p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["verdict"], "capped")
        self.assertIn("4 failed reviews on demo T-101", out["error"])
        gh = self.make_fake_gh("0" * 40, body="Part of T-101\nLeft: x")
        p, calls = self.ledger_review("by-pr", "--pr", "9", "--repo", "acme/demo", gh=gh)
        self.assertEqual((p.returncode, calls), (5, 0), "a caller that names only the PR is under the same cap")
        p, calls = self.ledger_review("check", "--cap-check", "--ledger-project", "demo", "--ledger-task", "T-101")
        self.assertEqual((p.returncode, calls), (5, 0))

    def test_a_planner_note_restarts_the_count_and_a_machine_note_does_not(self):  # T-306
        card = "Problem: divide is missing\nDone when: (1) it divides"
        p, calls = self.ledger_review("seed", *self.CARD, seed=[(50, self.CARD_ROW)] * 4, card=card)
        self.assertEqual((p.returncode, calls), (5, 0), p.stderr)
        for k, note in enumerate(("Note 2026-12-23: repeat 2026-12-23: 3 in 7 d (auth): x", "Note 2026-12-23: back to the planner: 4 failed reviews",
                                  "Review 2026-12-23: pr-intake: review of PR acme/demo#9 failed at abc1234: x", "Requeued 2026-12-23: Fix red check test on abc1234: x",
                                  "Requeued 2026-12-23: GitHub Actions billing outage on demo; blocking on cause demo-ci-billing")):
            card += "\n" + note
            p, calls = self.ledger_review(f"machine{k}", *self.CARD, card=card)
            self.assertEqual((p.returncode, calls), (5, 0), note)
        p, calls = self.ledger_review("decided", *self.CARD, card=card + "\nNote 2026-12-23: Decided: divide by zero raises")
        self.assertEqual((p.returncode, calls), (0, 1), p.stderr)
        p, calls = self.ledger_review("still", *self.CARD, card=card + "\nNote 2026-12-23: Decided: divide by zero raises")
        self.assertEqual((p.returncode, calls), (0, 1), "the old failures stay out of the count")

    def test_a_pr_without_a_card_is_capped_for_a_day(self):  # T-306
        row = {"project": "demo", "pr": "https://github.com/acme/demo/pull/9"}
        gh = self.make_fake_gh("0" * 40, body="no task here")
        p, calls = self.ledger_review("old", "--pr", "9", "--repo", "acme/demo", gh=gh, seed=[(25 * 60, row)] * 4)
        self.assertEqual((p.returncode, calls), (0, 1), p.stderr)
        p, calls = self.ledger_review("today", "--pr", "9", "--repo", "acme/demo", gh=gh, seed=[(60, row)] * 4)
        self.assertEqual((p.returncode, calls), (5, 0), p.stderr)

    def test_an_unreadable_ledger_lets_the_review_through_with_a_warning(self):  # T-306
        p, calls = self.ledger_review("noruns", *self.CARD, seed=[(60, self.CARD_ROW)] * 4, extra_env={"RUNS_BIN": "/bin/false"})
        self.assertEqual((p.returncode, calls), (0, 1), p.stderr)
        self.assertIn("review cap was not checked", p.stderr)

    def reviewed(self, name, fixture="01-clean", *flags, empty_commit=False, card_extra="", gate=None, answer=None, status="ok", gh_head=None, env=None):
        """One review run of a fixture in its own clone, sharing the verdict state of the test. Returns (proc, model calls, head sha)."""
        repo, base_sha, head, doc_path, meta = build_fixture_repo(FIXTURES / fixture, self.t / name)
        if empty_commit:  # a new head with the same diff against its base
            git(repo, "commit", "-q", "--allow-empty", "-m", "rebuilt")
            head = git(repo, "rev-parse", "HEAD")
        if card_extra:
            doc_path.write_text(doc_path.read_text(encoding="utf-8") + card_extra, encoding="utf-8")
        extra = []
        if gate is not None:
            g = self.t / f"{name}-gate.log"
            g.write_text(gate, encoding="utf-8")
            extra = ["--gate-log", str(g)]
        before = len(self.read_jsonl(self.calls_log))
        agent = self.make_fake_agent_run([{"text": answer or (FIXTURES / fixture / "answer.json").read_text(encoding="utf-8"), "status": status}])
        kw = {"gh": self.make_fake_gh(gh_head or head)} if gh_head or "--post" in flags else {}
        kw["extra_env"] = {"REVIEW_PR_VERDICT_DIR": str(self.t / "kept"), **(env or {})}
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], *self.CARD, *extra, *flags, agent_run=agent, **kw)
        return p, len(self.read_jsonl(self.calls_log)) - before, head

    def test_the_same_diff_card_and_builder_gets_its_verdict_back_without_a_model_call(self):  # T-310
        p1, calls1, head1 = self.reviewed("first", "01-clean")
        self.assertEqual((p1.returncode, calls1), (0, 1), p1.stderr)
        first = json.loads(p1.stdout)
        p2, calls2, head2 = self.reviewed("second", "01-clean", "--pr", "17", "--repo", "acme/demo", "--post", empty_commit=True)
        self.assertNotEqual(head1, head2)
        self.assertEqual((p2.returncode, calls2), (0, 0), p2.stdout + p2.stderr)
        again = json.loads(p2.stdout)
        self.assertEqual((again["verdict"], again["lines"], again["findings"], again["sha"]), (first["verdict"], first["lines"], first["findings"], head2))
        self.assertEqual(again["tokens"], {"in": 0, "out": 0, "cached": 0})
        status = [c for c in self.read_jsonl(self.gh_log) if c[:1] == ["api"]]
        self.assertEqual(len(status), 1)
        self.assertEqual(status[0][1], f"repos/acme/demo/statuses/{head2}")
        self.assertIn("state=success", " ".join(status[0]))

    def test_a_changed_diff_card_or_gate_log_is_a_new_review(self):  # T-310
        self.assertEqual(self.reviewed("a", "01-clean", gate="ok 1\n")[1], 1)
        self.assertEqual(self.reviewed("b", "01-clean", gate="ok 1\n")[1], 0)
        self.assertEqual(self.reviewed("c", "01-clean", gate="FAIL 1\n")[1], 1, "another gate log")
        self.assertEqual(self.reviewed("d", "01-clean", gate="ok 1\n", card_extra="\nNote: Decided: x\n")[1], 1, "another card text")
        self.assertEqual(self.reviewed("e", "02-missing-refuse", gate="ok 1\n")[1], 1, "another diff")
        self.assertEqual(self.reviewed("f", "01-clean", "--no-ledger", gate="ok 1\n")[1], 1, "--no-ledger (eval) always calls the model")

    def test_a_pass_comes_back_when_only_loop_notes_builders_or_ci_changed(self):  # T-366
        quote = importlib.machinery.SourceFileLoader("task_doc_quote", str(TASK_DOC)).load_module().quote  # the card reaches review-pr as `task-doc card` prints it
        note = "\n" + quote("Evidence 2026-12-28: PR acme/demo#17 red after one rerun at 966feda; pr-watch stopped. [proven]") + "\n"
        pr = ("--pr", "17", "--repo", "acme/demo")
        ci = {"REVIEW_CI": json.dumps([{"name": "test", "conclusion": "success"}])}
        self.assertEqual(self.reviewed("a", "01-clean", *pr, gh_head="x", env={"REVIEW_PR_CI_WAIT": "soon"})[1], 1)
        p, calls, _ = self.reviewed("b", "01-clean", *pr, "--built-by", "codex/other", card_extra=note, empty_commit=True, gh_head="x", env=ci)
        self.assertEqual((p.returncode, calls), (0, 0), p.stdout + p.stderr)
        self.assertTrue(json.loads(p.stdout)["reused"])
        self.assertEqual(self.reviewed("c", "01-clean", *pr, card_extra="\n" + quote("Note 2026-12-28: the reset path is still wrong") + "\n", gh_head="x")[1], 1, "a person's note")
        self.assertEqual(self.reviewed("d", "01-clean", *pr, "--risk", "risky", gh_head="x")[1], 1, "another risk")

    def test_a_fail_is_judged_again_when_the_ci_checks_changed(self):  # T-366
        pr = ("--pr", "17", "--repo", "acme/demo")
        ci = {"REVIEW_CI": json.dumps([{"name": "test", "conclusion": "success"}])}
        self.assertEqual(self.reviewed("a", "02-missing-refuse", *pr, gh_head="x")[1], 1)
        self.assertEqual(self.reviewed("b", "02-missing-refuse", *pr, gh_head="x")[1], 0, "the same input")
        self.assertEqual(self.reviewed("c", "02-missing-refuse", *pr, gh_head="x", env=ci)[1], 1, "green CI may be what it waited for")

    def test_a_review_that_gave_no_verdict_is_never_kept(self):  # T-310
        for k, st in enumerate(("limit", "auth", "error")):
            p, calls, _ = self.reviewed(f"bad{k}", "01-clean", status=st)
            self.assertGreaterEqual(calls, 1, (st, p.stderr))
        p, calls, _ = self.reviewed("junk", "01-clean", answer="not json at all")
        self.assertEqual((p.returncode, calls), (3, 2), p.stdout)  # the call and its retry
        self.assertEqual(list((self.t / "kept").glob("*.json")), [])
        p, calls, _ = self.reviewed("good", "01-clean")
        self.assertEqual((p.returncode, calls), (0, 1), "nothing was kept from the failures")

    def test_a_reuse_is_its_own_row_with_no_tokens_and_is_not_a_failed_review(self):  # T-310
        self.reviewed("one", "02-missing-refuse")
        self.reviewed("two", "02-missing-refuse")
        rows = self.ledger_rows()
        self.assertEqual([r.get("result") for r in rows], [None, "reused"], rows)
        self.assertEqual((rows[0]["verdict"], rows[1]["verdict"]), ("fail", "fail"))
        self.assertEqual((rows[1].get("tokens_in"), rows[1].get("tokens_out")), (0, 0))
        n = subprocess.run(["python3", str(RUNS), "reviews", "--project", "demo", "--task", "T-101"], capture_output=True, text=True,
                           env={**os.environ, "RUNS_FILE": str(self.t / "runs.jsonl")})
        self.assertEqual(n.stdout.strip(), "1", "the reuse is not a failed review of its own")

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

    def test_prose_around_the_json_and_one_foreign_path_are_accepted(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "prose")
        good = json.dumps({"lines": [{"id": i, "status": "met", "evidence": "calc.py:5, other/repo.py:3"} for i in ("D1", "D2", "R1", "C1")], "findings": []})
        agent = self.make_fake_agent_run([{"text": "Here is my review:\n" + good + "\nDone."}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.read_jsonl(self.calls_log)), 1)

    def test_evidence_with_no_existing_file_is_unusable_and_says_why(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "foreign")
        bad = json.dumps({"lines": [{"id": i, "status": "met", "evidence": "other/repo.py:3"} for i in ("D1", "D2", "R1", "C1")], "findings": []})
        agent = self.make_fake_agent_run([{"text": bad, "session_id": "s1"}, {"text": bad, "session_id": "s1"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 3)
        self.assertIn("other/repo.py", self.parse_json_stdout(p)["error"])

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

        # the same on risky work must FAIL: only normal work moves an unproven line to after deploy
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
        p2 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], "--risk", "risky", agent_run=agent2)
        self.assertEqual(p2.returncode, 1)
        out2 = self.parse_json_stdout(p2)
        self.assertEqual(out2["verdict"], "fail")

    def test_live_status_passes_a_done_line_that_waits_on_production(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "wait")
        def run(d1, r1="met", ev="calc.py:5"):
            ans = json.dumps({"lines": [{"id": "D1", "status": d1, "evidence": ev}, {"id": "D2", "status": "met", "evidence": "calc.py:5"},
                                        {"id": "R1", "status": r1, "evidence": "calc.py:6"}, {"id": "C1", "status": "met", "evidence": "calc.py:1"}], "findings": []})
            return self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                                   agent_run=self.make_fake_agent_run([{"text": ans}, {"text": ans}]))
        p = run("live")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.parse_json_stdout(p)["live_checks"]), 1)
        self.assertEqual(run("live", ev="needs a week").returncode, 3, "live must name the code that is done")
        self.assertEqual(run("met", r1="live").returncode, 3, "a refusal is proven by a test, never later")

    def answered(self, name, lines, *flags, findings=(), **kw):
        """One review of the clean fixture with the given status (or (status, evidence)) per criterion; the rest are met."""
        repo, base_sha, head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        rows = []
        for cid in ("D1", "D2", "R1", "C1"):
            st = lines.get(cid, "met")
            st, ev = st if isinstance(st, tuple) else (st, "calc.py:5")
            rows.append({"id": cid, "status": st, "evidence": ev})
        ans = json.dumps({"lines": rows, "findings": list(findings)})
        if "gh" not in kw and "--post" in flags:
            kw["gh"] = self.make_fake_gh(head)
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], *flags,
                            agent_run=self.make_fake_agent_run([{"text": ans}]), **kw)
        return p, head

    def test_an_unproven_done_line_on_normal_work_becomes_a_check_after_deploy(self):
        p, _ = self.answered("moved", {"D1": "not_proven"})
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(len(out["live_checks"]), 1)
        self.assertIn("divide", out["live_checks"][0])
        blocker = {"severity": "blocker", "file": "calc.py", "line": 1, "problem": "x", "scenario": "y"}
        for name, lines, kw in (("alldone", {"D1": "not_proven", "D2": "not_proven"}, {}),
                                ("unmet", {"D1": "not_proven", "D2": "not_met"}, {}),
                                ("blocked", {"D1": "not_proven"}, {"findings": [blocker]}),
                                ("refusal", {"R1": "not_proven"}, {}),
                                ("invariant", {"C1": "not_proven"}, {})):
            p, _ = self.answered(name, lines, **kw)
            self.assertEqual(p.returncode, 1, f"{name}: {p.stdout} {p.stderr}")

    def gh_with_body(self, head, body, ci="completed", edit_rc=0, body_rc=0, started_h=0.0):
        """gh whose PR has `body` and one check `test` on every commit; `pr edit` changes the body, and every write is logged."""
        store = self.t / "pr-body.txt"
        store.write_text(body, encoding="utf-8")
        run = {"name": "test", "status": ci, "conclusion": "success" if ci == "completed" else None,
               "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - started_h * 3600))}
        return write_exe(self.bin / "gh-body", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, sys, pathlib
            args, store = sys.argv[1:], pathlib.Path({str(store)!r})
            if args and "/check-runs" in args[-1]:
                print(json.dumps({{"check_runs": [{run!r}]}})); sys.exit(0)
            if args[:2] == ["pr", "view"] and args[-1] == "body":
                print(json.dumps({{"body": store.read_text()}})); sys.exit({body_rc})
            with open({str(self.gh_log)!r}, "a") as fh:
                fh.write(json.dumps(args) + "\\n")
            if args[:2] == ["pr", "edit"]:
                if {edit_rc}:
                    sys.exit({edit_rc})
                store.write_text(args[args.index("--body") + 1])
            if args[:2] == ["pr", "view"]:
                print(json.dumps({{"headRefOid": {head!r}}})); sys.exit(0)
            print("{{}}")
        """))

    def posted_with_body(self, name, body, **kw):
        repo, base_sha, head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        ans = json.dumps({"lines": [{"id": c, "status": "not_proven" if c == "D1" else "met", "evidence": "calc.py:5"} for c in ("D1", "D2", "R1", "C1")], "findings": []})
        self.gh_log.unlink(missing_ok=True)
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], "--pr", "17", "--repo", "acme/demo",
                            "--post", agent_run=self.make_fake_agent_run([{"text": ans}]), gh=self.gh_with_body(head, body, **kw))
        return p, self.read_jsonl(self.gh_log), (self.t / "pr-body.txt").read_text(encoding="utf-8")

    def test_checks_that_move_to_after_deploy_are_written_into_the_pr_body_before_the_pass(self):
        tracker = importlib.machinery.SourceFileLoader("tracker_for_review", str(REVIEW_PR.parent / "tracker")).load_module()
        for name, body in (("nobody", "Closes T-101"), ("none", "Closes T-101\n\nVerify after deploy: none"), ("own", "Closes T-101\n\n**Verify after deploy:** open /health")):
            p, calls, new = self.posted_with_body(name, body)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("divide", tracker.verify_check_of(new), f"{name}: {new!r}")
            self.assertTrue(new.startswith("Closes T-101"), new)
            kinds = [c[1] if c[0] == "pr" else c[0] for c in calls]
            self.assertLess(kinds.index("edit"), kinds.index("api"), kinds)
        self.assertIn("open /health", new)
        p, calls, again = self.posted_with_body("there", new)
        self.assertEqual((p.returncode, again, [c for c in calls if c[:2] == ["pr", "edit"]]), (0, new, []), p.stderr)

    def test_no_pass_is_posted_when_the_checks_cannot_be_written_down(self):
        for name, kw in (("noedit", {"edit_rc": 1}), ("noread", {"body_rc": 1})):
            p, calls, new = self.posted_with_body(name, "Closes T-101", **kw)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual(new, "Closes T-101")
            self.assertFalse([c for c in calls if c[0] == "api"], calls)

    def review_with_ci(self, name, ci, started_h=0.0, **env):
        """One review of the clean fixture whose PR has one check in state `ci`, begun `started_h` hours ago."""
        repo, base_sha, head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        ans = json.dumps({"lines": [{"id": c, "status": "met", "evidence": "calc.py:5"} for c in ("D1", "D2", "R1", "C1")], "findings": []})
        return self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], "--pr", "17", "--repo", "acme/demo",
                               *self.CARD, agent_run=self.make_fake_agent_run([{"text": ans}]), gh=self.gh_with_body(head, "x", ci=ci, started_h=started_h), extra_env=env)

    def test_no_model_is_called_while_checks_still_run(self):
        """T-366: 43 of 246 paid reviews in 4 days judged a diff again that had failed while its CI was still running."""
        for ci in ("in_progress", "queued"):
            p = self.review_with_ci(ci, ci, REVIEW_PR_CI_WAIT="0")
            self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
            self.assertIn("1 check(s) still running", self.parse_json_stdout(p)["error"])
        self.assertEqual(self.read_jsonl(self.calls_log), [], "a model was called")
        self.assertEqual([r for r in self.read_jsonl(self.t / "runs.jsonl") if r.get("step") == "review"], [])

    def test_a_running_check_is_waited_for_and_a_queued_one_is_not(self):
        t0 = time.monotonic()
        self.assertEqual(self.review_with_ci("run", "in_progress", REVIEW_PR_CI_WAIT="2").returncode, 3)
        self.assertGreaterEqual(time.monotonic() - t0, 2)
        t0 = time.monotonic()
        self.assertEqual(self.review_with_ci("queue", "queued", REVIEW_PR_CI_WAIT="60").returncode, 3)
        self.assertLess(time.monotonic() - t0, 30, "no runner is on: the wait is left to pr-intake")

    def test_a_check_that_ended_or_is_stuck_does_not_hold_the_review(self):
        for name, ci, hours in (("ended", "completed", 0), ("stuck", "queued", 25)):
            p = self.review_with_ci(name, ci, hours, REVIEW_PR_CI_WAIT="0")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    # T-337 part 2: after a judged fail the next review of the card looks only at what was open and what changed since
    BUG = {"severity": "blocker", "file": "calc.py", "line": 7, "problem": "ZERODIV is not refused", "scenario": "divide(1, 0)"}
    NIT = {"severity": "minor", "file": "calc.py", "line": 1, "problem": "NITPICK no docstring", "scenario": ""}

    def card_repo(self, name="again"):
        """The clean fixture plus a large file of its own, so a small repair is far less than half of the whole change."""
        repo, base_sha, _, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        (repo / "big.py").write_text("".join(f"def helper_{i}():\n    return {i}\n" for i in range(60)), encoding="utf-8")
        head = self.commit(repo, "more")
        return {"repo": repo, "base": base_sha, "head": head, "doc": doc_path, "built_by": meta["built_by"]}

    def commit(self, repo, msg):
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", msg)
        return git(repo, "rev-parse", "HEAD")

    def repair(self, c, old="must not be zero", new="must not be 0"):
        f = c["repo"] / "calc.py"
        f.write_text(f.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        c["head"] = self.commit(c["repo"], "repair")
        return c["head"]

    def card_review(self, c, statuses, *flags, findings=(), raw=None, **kw):
        """One review of the card; statuses answers exactly those ids. Returns (proc, the briefs the reviewer got)."""
        ans = raw or json.dumps({"lines": [{"id": i, "status": st, "evidence": "calc.py:5"} for i, st in statuses.items()], "findings": list(findings)})
        before = len(self.read_jsonl(self.calls_log))
        if "--post" in flags:
            kw["gh"] = self.make_fake_gh(c["head"])
        p = self.run_review("--dir", str(c["repo"]), "--base", c["base"], "--doc", str(c["doc"]), "--built-by", c["built_by"], *self.CARD, *flags,
                            agent_run=self.make_fake_agent_run([{"text": ans}]), extra_env={"REVIEW_PR_VERDICT_DIR": str(self.t / "kept")}, **kw)
        return p, [x["brief"] for x in self.read_jsonl(self.calls_log)[before:]]

    ALL_MET = {"D1": "met", "D2": "met", "R1": "met", "C1": "met"}

    def first_fail(self, c, **kw):
        p, briefs = self.card_review(c, {**self.ALL_MET, "D1": "not_met"}, findings=[self.BUG, self.NIT], **kw)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("def helper_59", briefs[0])

    def test_the_review_after_a_fail_judges_only_what_was_open_and_what_changed(self):
        c = self.card_repo()
        self.first_fail(c)
        first = c["head"]
        self.repair(c)
        p, briefs = self.card_review(c, {"D1": "met", "F1": "met"}, "--pr", "17", "--repo", "acme/demo", "--post")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        brief = briefs[0]
        for want in ("ZERODIV is not refused", "`divide(a, b)` returns", "must not be 0", "big.py"):
            self.assertIn(want, brief)
        self.assertNotIn("def helper_59", brief)
        out = self.parse_json_stdout(p)
        self.assertEqual([(l["id"], l["status"]) for l in out["lines"]], [(i, "met") for i in ("D1", "D2", "R1", "C1")])
        self.assertEqual([f["problem"] for f in out["findings"]], ["NITPICK no docstring"])
        self.assertEqual(out["findings_only"], first)
        comment = next(c_[c_.index("--body") + 1] for c_ in self.read_jsonl(self.gh_log) if c_[:2] == ["pr", "comment"])
        self.assertIn("Findings-only review", comment)
        self.assertIn(first[:12], comment)
        self.assertIn(f"findings-only since {first[:12]}", self.ledger_rows()[-1]["why"])

    def test_a_findings_only_fail_keeps_what_is_open_and_the_next_compares_with_it(self):
        c = self.card_repo()
        self.first_fail(c)
        second = self.repair(c)
        p, _ = self.card_review(c, {"D1": "met", "F1": "not_met"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual({f["problem"] for f in self.parse_json_stdout(p)["findings"]}, {"ZERODIV is not refused", "NITPICK no docstring"})
        self.repair(c, "must not be 0", "must be nonzero")
        p, briefs = self.card_review(c, {"F1": "met"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.parse_json_stdout(p)["findings_only"], second)
        self.assertNotIn("def helper_59", briefs[0])
        rows = [r for r in self.ledger_rows() if r["verdict"] == "fail"]
        self.assertEqual([r.get("result") for r in rows], [None, None])  # both count against REVIEW_CAP

    def test_a_moved_base_is_left_out_of_what_changed(self):
        c = self.card_repo()
        self.first_fail(c)
        git(c["repo"], "checkout", "-q", c["base"])
        (c["repo"] / "theirs.py").write_text("SOMEONE_ELSE = 1\n", encoding="utf-8")
        new_base = self.commit(c["repo"], "their change")
        git(c["repo"], "checkout", "-q", c["head"])
        git(c["repo"], "rebase", "-q", new_base)
        c["base"], c["head"] = new_base, git(c["repo"], "rev-parse", "HEAD")
        self.repair(c)
        p, briefs = self.card_review(c, {"D1": "met", "F1": "met"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("SOMEONE_ELSE", briefs[0])
        self.assertNotIn("def helper_59", briefs[0])

    def full_after(self, name, change, first=None, flags=()):
        """A first review, then `change`, then a review that must read the whole diff again."""
        c = self.card_repo(name)
        shutil.rmtree(self.t / "kept", ignore_errors=True)
        (self.t / "runs.jsonl").unlink(missing_ok=True)  # each case starts under the review cap
        if first:
            first(c)
        else:
            self.first_fail(c)
        change(c)
        p, briefs = self.card_review(c, self.ALL_MET, *flags)
        self.assertIn("def helper_59", briefs[0], name)
        self.assertNotIn("findings_only", self.parse_json_stdout(p), name)

    def test_anything_in_doubt_is_a_full_review(self):
        def card(c):
            self.repair(c)
            c["doc"].write_text(c["doc"].read_text(encoding="utf-8").replace("Complex numbers.", "Matrices."), encoding="utf-8")

        def gone(c):
            self.repair(c)
            f = self.t / "kept" / "open" / "demo.T-101.json"
            f.write_text(json.dumps({**json.loads(f.read_text()), "sha": "0" * 40}), encoding="utf-8")

        def garbled(c):
            self.repair(c)
            (self.t / "kept" / "open" / "demo.T-101.json").write_text('{"sha": 1}', encoding="utf-8")

        def rewritten(c):
            (c["repo"] / "big.py").write_text("".join(f"def helper_{i}():\n    return {i} * 2\n" for i in range(60)), encoding="utf-8")
            c["head"] = self.commit(c["repo"], "rewrite")

        def clashes(c):
            git(c["repo"], "checkout", "-q", c["base"])
            (c["repo"] / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\ndef theirs():\n    pass\n", encoding="utf-8")
            new_base = self.commit(c["repo"], "their change")
            git(c["repo"], "checkout", "-q", "-B", "rebuilt", new_base)
            git(c["repo"], "checkout", c["head"], "--", "big.py", "test_calc.py")
            (c["repo"] / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\ndef divide(a, b):\n    return a / b\n", encoding="utf-8")
            c["base"], c["head"] = new_base, self.commit(c["repo"], "rebuilt")

        def unsure(c):
            p, _ = self.card_review(c, {}, raw=json.dumps({"lines": [{"id": i, "status": "not_met", "evidence": "calc.py:5"} for i in self.ALL_MET],
                                                          "findings": [self.BUG], "card_wrong": "cannot be met"}))
            self.assertEqual(p.returncode, 1, p.stderr)

        def passed_since(c):
            self.first_fail(c)
            self.repair(c)
            p, _ = self.card_review(c, {"D1": "met", "F1": "met"})
            self.assertEqual(p.returncode, 0, p.stderr)

        self.full_after("card", card)
        self.full_after("gone", gone)
        self.full_after("garbled", garbled)
        self.full_after("rewritten", rewritten)
        self.full_after("clashes", clashes)
        self.full_after("unsure", self.repair, first=unsure)
        self.full_after("passed", lambda c: self.repair(c, "must not be 0", "is zero"), first=passed_since)
        self.full_after("risky", self.repair, flags=("--risk", "risky"))

    def sandbox_calls(self) -> list:
        return self.read_jsonl(self.t / "sandbox.jsonl")

    def test_agy_reviewer_runs_through_sandbox_run_as_an_agy_user(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "sb")
        ans = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": ans}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet", agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls, runs = self.sandbox_calls(), self.read_jsonl(self.calls_log)
        self.assertEqual(len(calls), 1, calls)
        a = calls[0]
        self.assertEqual(a[a.index("--user") + 1], "agy-1")
        wt = a[a.index("--dir") + 1]
        self.assertEqual(wt, runs[0]["opts"]["dir"])
        self.assertTrue(wt.startswith(str(self.t / "wtroot") + "/"), "the sandbox only accepts dirs under ~/work, so the review folder goes under wt")
        self.assertEqual(a[a.index("--ro") + 1], runs[0]["opts"]["brief"])
        self.assertEqual(int(a[a.index("--timeout") + 1]), 1260)
        self.assertEqual(runs[0]["opts"]["harness"], "agy")
        self.assertFalse(Path(wt).exists())
        self.assertEqual(list((self.t / "wtroot").iterdir()), [], "the review folder is removed")

    def test_scratch_dir_is_on_disk_for_the_reviewer_and_gone_after_sigterm(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "sb-term")
        seen = self.t / "seen.txt"
        agent = write_exe(self.bin / "hang-agent", f"#!/bin/sh\necho \"$TMPDIR\" >{seen}\nsleep 60 &\nwait\n")
        env = os.environ.copy()
        env.update(TASK_DOC_BIN=str(TASK_DOC), MODEL_FOR_BIN=str(MODEL_FOR), AGENT_RUN_BIN=str(agent),
                   SANDBOX_RUN_BIN=str(self.make_fake_sandbox()), AGENT_ACCOUNTS_BIN=str(self.make_fake_accounts(["agy-1"])),
                   REVIEW_PR_TMP_ROOT=str(self.t / "wtroot"))
        env.pop("MODEL_FOR_HARNESS", None)
        proc = subprocess.Popen(["python3", str(REVIEW_PR), "--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(100):
            if seen.exists() and seen.read_text().strip():
                break
            time.sleep(0.1)
        scratch = seen.read_text().strip()
        self.assertTrue(scratch.startswith(str(self.t / "wtroot") + "/") and scratch.endswith("/wt/.scratch"), f"TMPDIR must be on disk inside the review worktree, got {scratch!r}")
        self.assertTrue(Path(scratch).is_dir())
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assertFalse(Path(scratch).exists(), "the scratch dir is gone after kill -TERM")
        self.assertEqual(list((self.t / "wtroot").iterdir()), [], "the review folder is removed after kill -TERM")

    def test_the_retry_keeps_the_same_sandbox_user_and_reads_retry_md(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "sb-retry")
        good = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": "not json", "session_id": "s7"}, {"text": good, "session_id": "s7"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet", agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls, runs = self.sandbox_calls(), self.read_jsonl(self.calls_log)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][calls[1].index("--user") + 1], calls[0][calls[0].index("--user") + 1])
        self.assertEqual(calls[1][calls[1].index("--ro") + 1], runs[1]["opts"]["brief"])
        self.assertTrue(runs[1]["opts"]["brief"].endswith("retry.md"))
        self.assertEqual(runs[1]["opts"].get("resume"), "s7")

    def agy_review_as(self, name: str, accounts: list, left: dict, rc: int = 0) -> tuple[str, list]:
        """(the sandbox user the reviewer ran as, the users agent-quota was asked about)."""
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
        good = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        for f in ("sandbox.jsonl", "quota.txt", "runs.jsonl"):
            (self.t / f).unlink(missing_ok=True)
        env = {"AGENT_ACCOUNTS_BIN": str(self.make_fake_accounts(accounts, "accounts-" + name)), "AGENT_QUOTA_BIN": str(self.make_fake_quota(left, rc, "quota-" + name))}
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet",
                            agent_run=self.make_fake_agent_run([{"text": good}]), extra_env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        a, asked = self.sandbox_calls()[0], self.t / "quota.txt"
        return a[a.index("--user") + 1], asked.read_text().split() if asked.exists() else []

    def test_one_agy_account_with_quota_is_used(self):
        self.assertEqual(self.agy_review_as("q-one", ["agy-1"], {}), ("agy-1", ["agy-1"]))

    def test_an_empty_first_agy_account_gives_way_to_one_with_quota(self):
        self.assertEqual(self.agy_review_as("q-second", ["agy-1", "agy-2"], {"agy-1": 0}), ("agy-2", ["agy-1", "agy-2"]))

    def test_with_every_agy_account_empty_none_is_called_and_the_next_model_reviews(self):  # T-356: 116 calls of 2 minutes in 7 days
        good = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        for name, accounts in (("q-none-one", ["agy-1"]), ("q-none-two", ["agy-1", "agy-2"])):
            with self.subTest(accounts=accounts):
                repo, base_sha, _head, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / name)
                for f in (self.calls_log, self.t / "runs.jsonl"):
                    f.unlink(missing_ok=True)
                env = {"AGENT_ACCOUNTS_BIN": str(self.make_fake_accounts(accounts, "accounts-" + name)),
                       "AGENT_QUOTA_BIN": str(self.make_fake_quota(dict.fromkeys(accounts, 0), 0, "quota-" + name))}
                args = ("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet")
                p = self.run_review(*args, agent_run=self.make_fake_agent_run([{"text": good}]), extra_env=env)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual([r["opts"]["harness"] for r in self.read_jsonl(self.calls_log)], ["claude"])
                self.assertEqual(self.sandbox_calls(), [])
                self.assertNotIn("agy", {r.get("harness") for r in self.read_jsonl(self.t / "runs.jsonl")}, "nothing ran, so no row")

    def test_with_every_agy_account_empty_and_no_other_model_the_answer_is_a_limit(self):  # T-356
        repo, base_sha, _head, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "q-last")
        model_for = write_exe(self.bin / "model-for-last", "#!/usr/bin/env python3\nimport json\n"
                              'print(json.dumps({"step": "review", "harness": "agy", "model": "gemini-4-hydrogen-high", "effort": None, "next": None}))\n')
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet", model_for=model_for,
                            agent_run=self.make_fake_agent_run([{"text": "{}"}]),
                            extra_env={"AGENT_QUOTA_BIN": str(self.make_fake_quota({"agy-1": 0, "agy-2": 0}, 0, "quota-last"))})
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout.splitlines()[-1])["status"], "limit")
        self.assertFalse(self.calls_log.exists())

    def test_a_failing_agent_quota_keeps_the_first_agy_account(self):
        self.assertEqual(self.agy_review_as("q-fail", ["agy-1", "agy-2"], {}, rc=2)[0], "agy-1")

    def test_no_agy_account_goes_straight_to_the_next_model(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "sb-none")
        good = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": good}])
        env = {"AGENT_ACCOUNTS_BIN": str(self.make_fake_accounts([], "no-accounts"))}
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet", agent_run=agent, extra_env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        runs = self.read_jsonl(self.calls_log)
        self.assertEqual([r["opts"]["harness"] for r in runs], ["claude"], "no agy reviewer ran: neon and hydrogen are skipped at once")
        self.assertEqual(self.sandbox_calls(), [])

    def test_claude_reviewer_is_not_sandboxed(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "sb-claude")
        good = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        agent = self.make_fake_agent_run([{"text": good}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent,
                            extra_env={"MODEL_FOR_HARNESS": "claude"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read_jsonl(self.calls_log)[0]["opts"]["harness"], "claude")
        self.assertEqual(self.sandbox_calls(), [])

    # ---- T-259: status description, family refusal, risky probe, one-command mode ----

    def post_args(self, repo, base_sha, doc_path, built_by, *more):
        return ["--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", built_by, "--pr", "17", "--repo", "acme/demo", "--post", *more]

    def test_status_description_names_reviewer_and_builder(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "desc")
        agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"]), agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual(p.returncode, 0, p.stderr)
        status = self.read_jsonl(self.gh_log)[2]
        desc = next(a for a in status if a.startswith("description="))
        self.assertEqual(desc, "description=review-pr: pass (claude-opus-5-5-high; built by gemini-helium-high)")

    def test_description_is_cut_to_140_characters(self):
        repo, base_sha, head_sha, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "desc140")
        agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, "gemini-helium-high-" + "x" * 200), agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual(p.returncode, 0, p.stderr)
        desc = next(a for a in self.read_jsonl(self.gh_log)[2] if a.startswith("description="))
        self.assertEqual(len(desc[len("description="):]), 140)

    def test_reviewer_of_the_builders_family_is_refused(self):
        repo, base_sha, _head, doc_path, _meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "family")
        fake_mf = write_exe(self.bin / "fake-model-for-fam", textwrap.dedent("""\
            #!/usr/bin/env python3
            import json
            print(json.dumps({"step": "review", "harness": "agy", "model": "claude-opus-5-5-high", "effort": None, "next": None}))
        """))
        agent = self.make_fake_agent_run([{"text": "{}"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "claude-opus-5-5", model_for=fake_mf, agent_run=agent)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("family", p.stderr)
        self.assertEqual(self.read_jsonl(self.calls_log), [])

    def risky_answer(self, probe=None):
        base = json.loads((FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8"))
        if probe is not None:
            base["probe"] = probe
        return json.dumps(base)

    def test_risky_work_carries_a_probe_into_the_comment(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "probe")
        probe = {"command": "python3 test_calc.py", "output": "ok\nRan 2 tests\nOK"}
        agent = self.make_fake_agent_run([{"text": self.risky_answer(probe)}])
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"], "--risk", "risky"), agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        body = self.read_jsonl(self.gh_log)[1][self.read_jsonl(self.gh_log)[1].index("--body") + 1]
        lines = body.splitlines()
        i = next(n for n, l in enumerate(lines) if l.startswith("Probe: "))
        self.assertEqual(lines[i], "Probe: python3 test_calc.py")
        self.assertEqual(lines[i + 1:i + 4], ["    ok", "    Ran 2 tests", "    OK"])
        self.assertIn("Probe", self.read_jsonl(self.calls_log)[0]["brief"])
        self.assertEqual(json.loads(p.stdout.splitlines()[-1])["probe"], probe)

    def test_risky_work_without_probe_or_verify_line_is_not_a_pass(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "noprobe")
        agent = self.make_fake_agent_run([{"text": self.risky_answer()}])
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"], "--risk", "risky"), agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "fail")
        self.assertTrue(any("probe" in f["problem"] and "Verify after deploy" in f["problem"] for f in out["findings"]), out["findings"])
        self.assertIn("state=failure", " ".join(self.read_jsonl(self.gh_log)[-1]))

    def test_risky_work_with_a_verify_after_deploy_line_passes_without_probe(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "verify")
        agent = self.make_fake_agent_run([{"text": self.risky_answer()}])
        gh = self.make_fake_gh(head_sha, body="## What changed\nx\n\nVerify after deploy: run review-pr on a fresh PR and read its status\n")
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"], "--risk", "risky"), agent_run=agent, gh=gh)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_non_risky_output_and_prompt_are_unchanged(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "plain")
        agent = self.make_fake_agent_run([{"text": self.risky_answer({"command": "x", "output": "y"})}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("probe", self.parse_json_stdout(p))
        self.assertNotIn("Probe", self.read_jsonl(self.calls_log)[0]["brief"])

    def test_a_malformed_probe_on_risky_work_is_retried(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "badprobe")
        agent = self.make_fake_agent_run([{"text": self.risky_answer({"command": "", "output": 3}), "session_id": "s5"},
                                          {"text": self.risky_answer({"command": "python3 test_calc.py", "output": "OK"}), "session_id": "s5"}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"], "--risk", "risky", agent_run=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("probe", self.read_jsonl(self.calls_log)[1]["brief"])

    # one-command mode: a clone with a PR ref, a conf, a tracker row, a fake gh that serves the PR
    def one_command_setup(self, name, doc_in_tracker=False, risky_file=False, fork=False, agent_col="", runner="build-task", card_extra=None):
        w = self.t / name
        origin = w / "origin.git"
        work = w / "seed"
        build_fixture_repo(FIXTURES / "01-clean", w)  # seed repo at w/repo with base + change
        seed = w / "repo"
        git(seed, "branch", "-M", "main")
        base_sha = git(seed, "rev-parse", "HEAD~1")
        head_sha = git(seed, "rev-parse", "HEAD")
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True, capture_output=True)
        git(origin, "update-ref", "refs/pull/17/head", head_sha)
        git(origin, "update-ref", "refs/heads/main", base_sha)
        clone = w / "clone"
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
        confdir = w / "conf"
        confdir.mkdir()
        (confdir / "demo.conf").write_text(f'TRACKER_REPO=acme/tracker\nCODE_REPO=acme/demo\nWORK_BASE=main\nREPO_DIR={clone}\nRUNNER={runner}\n', encoding="utf-8")
        cols = [["Priority", "P1"], ["Acceptance criteria", "- divide(a, b) returns a / b\n- divide(a, 0) raises ValueError"]]
        if doc_in_tracker:
            cols.append(["Doc", "docs/T-101.md"])
        if agent_col:
            cols.append(["Agent", agent_col])
        card = {"task": "T-101", "title": "Add divide helper", "status": "In review", "columns": cols + (card_extra or []), "work": []}
        tracker = write_exe(self.bin / f"fake-tracker-{name}", f"#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps({card!r}))\n")
        rsw = write_exe(self.bin / f"fake-rsw-{name}", f"#!/bin/sh\necho {runner}\n")
        doc_text = (FIXTURES / "01-clean" / "doc.md").read_text(encoding="utf-8").replace("BASE_SHA", base_sha)
        route = {
            "pr": {"head": {"sha": head_sha, "repo": {"full_name": "someone/fork" if fork else "acme/demo"}}, "base": {"ref": "main"}, "body": ""},
            "files": [{"filename": "deploy/run.sh" if risky_file else "calc.py"}],
            "commits": [{"commit": {"message": "x\n\nCo-Authored-By: Gemini Helium High <noreply@example.invalid>"}}],
            "doc": doc_text,
        }
        gh = write_exe(self.bin / f"fake-gh-{name}", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, sys
            a = sys.argv[1:]
            open({str(self.gh_log)!r}, "a").write(json.dumps(a) + "\\n")
            r = {route!r}
            if a[0] == "pr" and a[1] == "view":
                print(json.dumps({{"headRefOid": r["pr"]["head"]["sha"], "body": ""}}))
            elif a[0] == "api" and "contents/" in a[-1]:
                print(r["doc"])
            elif a[0] == "api" and "/check-runs" in a[-1]:
                print(json.dumps({{"check_runs": [{{"name": "lint-build-test", "status": "completed", "conclusion": "success"}}]}}))
            elif a[0] == "api" and a[-1].endswith("/files?per_page=100"):
                print(json.dumps(r["files"]))
            elif a[0] == "api" and a[-1].endswith("/commits?per_page=100"):
                print(json.dumps(r["commits"]))
            elif a[0] == "api" and "/pulls/" in a[-1]:
                print(json.dumps(r["pr"]))
            else:
                print(json.dumps({{"ok": True}}))
        """))
        # task-doc card --for-review is task-doc's own subcommand; this stand-in prints the doc it would and logs its arguments
        td = write_exe(self.bin / f"fake-task-doc-{name}", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, os, sys
            a = sys.argv[1:]
            if a and a[0] == "card":
                open({str(self.t / "taskdoc.jsonl")!r}, "a").write(json.dumps(a) + "\\n")
                print("---\\ntask: T-101\\nproject: demo\\nrepo: demo\\nbase: abc1234\\nrisk: normal\\nsize: normal\\nby: x\\n---\\n\\n# T-101: Add divide helper\\n\\n## Problem\\nAdd divide helper\\n\\n## Done when\\n1. divide(a, b) returns a / b\\n2. divide(a, 0) raises ValueError\\n")
                sys.exit(0)
            os.execv(sys.executable, [sys.executable, {str(TASK_DOC)!r}, *a])
        """))
        env = {"PR_INTAKE_CONF_DIR": str(confdir), "TRACKER_BIN": str(tracker), "ROUTINE_SWITCH_BIN": str(rsw), "TASK_DOC_BIN": str(td)}
        return clone, head_sha, gh, env

    def one_command(self, name, answer, **kw):
        clone, head_sha, gh, env = self.one_command_setup(name, **kw)
        agent = self.make_fake_agent_run([{"text": answer}])
        p = self.run_review("--pr", "17", "--repo", "acme/demo", "--task", "T-101", "--project", "demo", "--post", agent_run=agent, gh=gh, extra_env=env)
        return p, clone, head_sha

    def test_one_command_reviews_a_pr_whose_card_has_no_doc(self):
        p, clone, head_sha = self.one_command("oc1", self.one_command_answer())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)  # the synthesized doc has D1 and D2 only
        calls = self.read_jsonl(self.calls_log)
        self.assertTrue(calls, p.stdout + p.stderr)
        brief = calls[0]["brief"]
        self.assertIn("divide(a, b) returns a / b", brief)
        self.assertIn("divide(a, 0) raises ValueError", brief)
        self.assertIn("D1", brief)
        self.assertIn("D2", brief)
        self.assertNotIn("R1:", brief)
        card_call = self.read_jsonl(self.t / "taskdoc.jsonl")[0]
        self.assertEqual(card_call[:4], ["card", "T-101", "--project", "demo"])
        for flag in ("--repo", "--base", "--risk", "--for-review"):
            self.assertIn(flag, card_call)
        # built-by came from the commit trailer, and the clone has no leftover review worktree
        self.assertEqual(git(clone, "worktree", "list", "--porcelain").count("worktree "), 1)

    def one_command_answer(self):
        return json.dumps({"lines": [{"id": "D1", "status": "met", "evidence": "calc.py:5"}, {"id": "D2", "status": "met", "evidence": "calc.py:6"}], "findings": []})

    def test_one_command_brief_carries_the_green_ci_check_of_the_reviewed_sha(self):
        p, clone, head_sha = self.one_command("oc-ci", self.one_command_answer())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        brief = self.read_jsonl(self.calls_log)[0]["brief"]
        self.assertIn("## CI Result on " + head_sha[:12], brief)
        self.assertIn("- lint-build-test: success", brief)
        self.assertIn("a `success` check", brief)

    def test_one_command_posts_the_review_and_status(self):
        p, clone, head_sha = self.one_command("oc2", self.one_command_answer())
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        gh_calls = self.read_jsonl(self.gh_log)
        post = [c for c in gh_calls if c[:1] == ["api"] and any(x.startswith("context=routine/review") for x in c)]
        self.assertEqual(len(post), 1)
        desc = next(x for x in post[0] if x.startswith("description="))
        self.assertTrue(desc.startswith("description=review-pr: pass (") and "built by gemini/helium-high" in desc, desc)
        comment = next(c for c in gh_calls if c[:2] == ["pr", "comment"])
        self.assertTrue(comment[comment.index("--body") + 1].startswith(f"Review: APPROVE {head_sha}"))

    def test_one_command_uses_the_rows_doc_and_agent_when_it_has_them(self):
        p, clone, head_sha = self.one_command("oc3", (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8"), doc_in_tracker=True, agent_col="gemini-helium-high")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        brief = self.read_jsonl(self.calls_log)[0]["brief"]
        self.assertIn("Add divide helper with zero check", brief, "the row's own Doc is used")
        self.assertIn("built by gemini-helium-high", " ".join(next(c for c in self.read_jsonl(self.gh_log) if any(x.startswith("description=") for x in c))))

    def test_one_command_names_an_earlier_gemini_builder_from_the_card(self):
        p, _clone, _sha = self.one_command("oc-mixed", self.one_command_answer(), agent_col="agy/helium-high@vps, claude/sonnet@vps")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual({c["opts"]["model"] for c in self.read_jsonl(self.calls_log)}, {"claude-opus-5-5-high"})
        self.assertIn("built by agy/helium-high@vps,claude/sonnet@vps", str(self.read_jsonl(self.gh_log)))

    def test_one_command_marks_risky_paths_risky(self):
        p, clone, head_sha = self.one_command("oc4", self.one_command_answer(), risky_file=True)
        self.assertEqual(p.returncode, 1, "risky work with no probe is not a pass: " + p.stdout + p.stderr)
        self.assertIn("Probe", self.read_jsonl(self.calls_log)[0]["brief"])

    def test_one_command_refuses_a_fork(self):
        p, clone, head_sha = self.one_command("oc5", self.one_command_answer(), fork=True)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.read_jsonl(self.calls_log), [])

    def test_one_command_on_a_client_lane_never_picks_gemini(self):
        p, clone, head_sha = self.one_command("oc6", self.one_command_answer(), runner="claude")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"claude"})

    def test_one_command_with_an_unreadable_runner_is_a_client_lane(self):
        clone, head_sha, gh, env = self.one_command_setup("oc7")
        env["ROUTINE_SWITCH_BIN"] = str(write_exe(self.bin / "rsw-broken", "#!/bin/sh\nexit 1\n"))
        agent = self.make_fake_agent_run([{"text": self.one_command_answer()}])
        p = self.run_review("--pr", "17", "--repo", "acme/demo", "--task", "T-101", "--project", "demo", "--post", agent_run=agent, gh=gh, extra_env=env)
        self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"claude"}, p.stdout + p.stderr)

    def test_client_lane_never_reaches_agy_or_the_sandbox(self):
        # the lane's runner is not build-task; the caller's env even pins nothing; routing's chain starts with agy models
        for how in ("project", "repo-only"):
            with self.subTest(how=how):
                self.calls_log.unlink(missing_ok=True)
                (self.t / "sandbox.jsonl").unlink(missing_ok=True)
                repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / f"cl-{how}")
                conf = self.t / f"cl-conf-{how}"
                conf.mkdir()
                (conf / "demo.conf").write_text("CODE_REPO=acme/demo\nRUNNER=claude\n", encoding="utf-8")
                rsw = write_exe(self.bin / f"rsw-cl-{how}", "#!/bin/sh\nexit 1\n")
                agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
                extra = ["--project", "demo"] if how == "project" else []
                p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                                    "--pr", "17", "--repo", "acme/demo", *extra, agent_run=agent, gh=self.make_fake_gh(head_sha),
                                    extra_env={"PR_INTAKE_CONF_DIR": str(conf), "ROUTINE_SWITCH_BIN": str(rsw), "MODEL_FOR_HARNESS": "agy"})
                self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"claude"}, p.stdout + p.stderr)
                self.assertEqual(self.sandbox_calls(), [])

    def test_a_repo_with_no_lane_conf_or_a_different_code_repo_is_a_client_lane(self):
        for name, content in (("none", None), ("other", "CODE_REPO=acme/other\nRUNNER=build-task\n")):
            with self.subTest(conf=name):
                self.calls_log.unlink(missing_ok=True)
                repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / f"nc-{name}")
                conf = self.t / f"nc-conf-{name}"
                conf.mkdir()
                if content:
                    (conf / "demo.conf").write_text(content, encoding="utf-8")
                agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
                p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                                    "--pr", "17", "--repo", "acme/demo", "--project", "demo", agent_run=agent, gh=self.make_fake_gh(head_sha),
                                    extra_env={"PR_INTAKE_CONF_DIR": str(conf)})
                self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"claude"}, p.stdout + p.stderr)

    def test_a_build_task_lane_may_use_agy(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "bt")
        agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet",
                            "--pr", "17", "--repo", "acme/demo", "--project", "demo", agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"agy"}, p.stdout + p.stderr)

    def test_a_build_task_lane_of_a_repo_routing_does_not_name_stays_on_claude(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "btc")
        for how in (("--project", "demo"), ("--repo", "acme/demo")):
            with self.subTest(how=how):
                self.calls_log.unlink(missing_ok=True)
                agent = self.make_fake_agent_run([{"text": (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")}])
                p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "sonnet", *how, agent_run=agent,
                                    gh=self.make_fake_gh(head_sha), extra_env={"MODEL_FOR_ROUTING": str(REPO / "lib" / "routing.json")})
                self.assertEqual({c["opts"]["harness"] for c in self.read_jsonl(self.calls_log)}, {"claude"}, p.stdout + p.stderr)

    def test_a_large_diff_shows_code_first_and_names_the_rest(self):
        import importlib.machinery, importlib.util
        ld = importlib.machinery.SourceFileLoader("review_pr_mod", str(Path(__file__).resolve().parent.parent / "bin" / "review-pr"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader(ld.name, ld)); ld.exec_module(m)
        part = lambda n, size: f"diff --git a/{n} b/{n}\n+" + "x" * size + "\n"
        diff = part("tests/testdata/a.golden", 300) + part("tests/test_a.py", 300) + part("src/a.py", 300)
        self.assertEqual(m.fit_diff(diff, 5000, "b h"), (diff, ""))
        shown, rest = m.fit_diff(diff, 700, "b h")
        self.assertTrue(shown.startswith("diff --git a/src/a.py")); self.assertIn("tests/test_a.py", shown)
        self.assertIn("git diff b h -- <file>", rest); self.assertIn("- tests/testdata/a.golden", rest); self.assertNotIn("src/a.py", rest)

    def test_a_doc_without_criteria_is_refused(self):
        fdir = sorted(p for p in FIXTURES.iterdir() if p.is_dir())[0]
        repo, base_sha, _, doc_path, _ = build_fixture_repo(fdir, self.t / "nocrit")
        doc_path.write_text(doc_path.read_text(encoding="utf-8").replace("## Done when", "## Notes"), encoding="utf-8")
        ans = json.dumps({"verdict": "pass", "lines": [], "findings": []})
        agent = self.make_fake_agent_run([{"text": ans}, {"text": ans}])
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", "claude/opus", "--risk", "normal", agent_run=agent)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("nothing to judge", p.stderr)
        self.assertEqual(self.read_jsonl(self.calls_log), [])

    def test_one_command_needs_its_flags(self):
        p = self.run_review("--pr", "17", "--repo", "acme/demo", "--post")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--task", p.stderr)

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

    def test_card_wrong_posts_fail_and_records_why_in_ledger(self):
        repo, base_sha, head_sha, doc_path, meta = build_fixture_repo(FIXTURES / "02-missing-refuse", self.t / "cw-fail")
        ans = json.loads((FIXTURES / "02-missing-refuse" / "answer.json").read_text(encoding="utf-8"))
        reason = "The latest decision cancelled this work."
        ans["card_wrong"] = reason
        agent = self.make_fake_agent_run([{"text": json.dumps(ans)}])
        p = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"], *self.CARD),
                            agent_run=agent, gh=self.make_fake_gh(head_sha))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "fail")
        self.assertEqual(out["card_wrong"], reason)
        status = [c for c in self.read_jsonl(self.gh_log) if c[:1] == ["api"]][0]
        self.assertIn("state=failure", " ".join(status))
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["why"], reason)

        # Reply without card_wrong behaves as today, with first non-minor finding as why
        self.gh_log.unlink()
        ans_plain = json.loads((FIXTURES / "02-missing-refuse" / "answer.json").read_text(encoding="utf-8"))
        p2 = self.run_review(*self.post_args(repo, base_sha, doc_path, meta["built_by"], *self.CARD),
                             agent_run=self.make_fake_agent_run([{"text": json.dumps(ans_plain)}]),
                             gh=self.make_fake_gh(head_sha))
        self.assertEqual(p2.returncode, 1, p2.stdout + p2.stderr)
        out2 = self.parse_json_stdout(p2)
        self.assertNotIn("card_wrong", out2)
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[1]["why"] and len(rows[1]["why"]) <= 300, rows[1])
        first_non_minor = next(f["problem"] for f in ans_plain["findings"] if f["severity"] != "minor")
        self.assertEqual(rows[1]["why"], " ".join(first_non_minor.split())[:300])

    def test_card_wrong_on_passing_review_is_ignored_and_logged(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "cw-pass")
        ans = json.loads((FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8"))
        ans["card_wrong"] = "Mistaken card wrong flag on a pass."
        p = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                            *self.CARD, agent_run=self.make_fake_agent_run([{"text": json.dumps(ans)}]))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = self.parse_json_stdout(p)
        self.assertEqual(out["verdict"], "pass")
        self.assertNotIn("card_wrong", out)
        self.assertIn("card_wrong", p.stderr)

    def test_every_failed_review_ledger_row_has_non_empty_why_max_300(self):
        repo, base_sha, _head, doc_path, meta = build_fixture_repo(FIXTURES / "01-clean", self.t / "why-long")
        long_problem = "B" * 450
        ans_long = {
            "lines": [{"id": "D1", "status": "not_met", "evidence": "calc.py:1"}, *({"id": i, "status": "met", "evidence": "calc.py:1"} for i in ("D2", "R1", "C1"))],
            "findings": [
                {"severity": "minor", "file": "calc.py", "line": 1, "problem": "minor ignored", "scenario": "x"},
                {"severity": "blocker", "file": "calc.py", "line": 1, "problem": long_problem, "scenario": "x"},
            ],
        }
        p1 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                             *self.CARD, agent_run=self.make_fake_agent_run([{"text": json.dumps(ans_long)}]))
        self.assertEqual(p1.returncode, 1, p1.stdout + p1.stderr)

        # Unmet line with no non-minor findings
        ans_unmet = {
            "lines": [{"id": "D1", "status": "not_met", "evidence": "calc.py:1"}, *({"id": i, "status": "met", "evidence": "calc.py:1"} for i in ("D2", "R1", "C1"))],
            "findings": [],
        }
        p2 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                             *self.CARD, agent_run=self.make_fake_agent_run([{"text": json.dumps(ans_unmet)}]))
        self.assertEqual(p2.returncode, 1, p2.stdout + p2.stderr)

        # Unusable response (retried once -> 2 failed rows)
        p3 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                             *self.CARD, agent_run=self.make_fake_agent_run([{"text": "not json", "session_id": "s1"}, {"text": "still not json", "session_id": "s1"}]))
        self.assertEqual(p3.returncode, 3, p3.stdout + p3.stderr)

        # Unstarted limit response (falls back to next model which passes)
        good_ans = (FIXTURES / "01-clean" / "answer.json").read_text(encoding="utf-8")
        p4 = self.run_review("--dir", str(repo), "--base", base_sha, "--doc", str(doc_path), "--built-by", meta["built_by"],
                             *self.CARD, agent_run=self.make_fake_agent_run([{"status": "limit", "session_id": "", "error": "quota hit"}, {"text": good_ans}]))
        self.assertEqual(p4.returncode, 0, p4.stdout + p4.stderr)

        fails = [r for r in self.ledger_rows() if r.get("verdict") == "fail"]
        self.assertEqual(len(fails), 5, fails)
        for r in fails:
            self.assertTrue(isinstance(r.get("why"), str) and r["why"].strip(), f"missing why on {r}")
            self.assertLessEqual(len(r["why"]), 300, f"why too long on {r}")
        self.assertEqual(fails[0]["why"], "B" * 300)
        self.assertIn("D1", fails[1]["why"])
        self.assertIn("quota hit", fails[4]["why"])


class ReviewPromptScratchTest(unittest.TestCase):
    """T-376: reviewers must be told to leave scratch files alone (rm -rf is refused; the folder goes when the review ends)."""
    SENTENCE = ("Leave scratch files where they are: `rm -rf` on them is refused, "
                "and the folder is removed when the review ends.")

    def test_both_prompts_say_leave_scratch_files(self):
        for name in ("review-prompt.md", "review-followup-prompt.md"):
            text = " ".join((REPO / "lib" / name).read_text(encoding="utf-8").split())
            self.assertIn(self.SENTENCE, text, name)


if __name__ == "__main__":
    unittest.main()
