#!/usr/bin/env python3
"""Tests for routines/bin/build-task using fake scripts and a temporary bare git repo as origin.
No network, no real models.
Usage: python3 routines/tests/test_build_task.py"""
import json
import time
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
BUILD_TASK = REPO / "routines" / "bin" / "build-task"
REVIEW_PR = REPO / "routines" / "bin" / "review-pr"
TASK_DOC = REPO / "routines" / "bin" / "task-doc"
MODEL_FOR = REPO / "routines" / "bin" / "model-for"
RUNS = REPO / "routines" / "bin" / "runs"
BUILDER_RULES = REPO / "lib" / "builder-rules.md"

sys.path.insert(0, str(REPO / "claude-remote-hooks"))
from token_guard import policy as tg_policy  # noqa: E402


def write_exe(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def make_doc(base_sha: str, *, task="T-42", project="demo", repo="acme/demo", risk="normal", size="small",
             files=None, gate="python3 test_app.py", real_path="Real path: python3 test_app.py exits 0.") -> str:
    files_md = "\n".join(f"- `{f}`" for f in (files or ["app.py", "test_app.py"]))
    return (
        f"---\n"
        f"task: {task}\n"
        f"project: {project}\n"
        f"repo: {repo}\n"
        f"base: {base_sha}\n"
        f"risk: {risk}\n"
        f"size: {size}\n"
        f"by: claude/opus@laptop\n"
        f"---\n\n"
        f"# {task}: Add multiply helper\n\n"
        f"## Problem\n"
        f"On 2026-12-20, 3 callers needed a multiply helper with integer validation.\n\n"
        f"## Files\n"
        f"{files_md}\n\n"
        f"## Done when\n"
        f"1. `multiply(a, b)` returns `a * b`.\n"
        f"2. {real_path}\n\n"
        f"## Tests\n"
        f"- Failing first: `test_multiply` fails before `multiply` is added.\n"
        f"- Gate: `{gate}`\n\n"
        f"## Must refuse\n"
        f"- Non-numeric inputs raise `TypeError`.\n\n"
        f"## Must not change\n"
        f"- `add(a, b)` keeps returning `a + b`.\n\n"
        f"## Decisions\n"
        f"- Keep helpers in `app.py`.\n\n"
        f"## Out of scope\n"
        f"- Matrix multiplication.\n\n"
        f"## Output format\n"
        f"- One PR with the change and its test.\n\n"
        f"## Tools and sources\n"
        f"- The code named under Files.\n\n"
        f"## Evidence\n"
        f"- Seen on the real run.\n"
    )


class BuildTaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pin = mock.patch.dict(os.environ); pin.start(); self.addCleanup(pin.stop); os.environ.pop("MODEL_FOR_HARNESS", None); os.environ.pop("MODEL_FOR_OUT_GROUPS", None)  # the caller's routing pin must not change a fixture
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        routing = json.loads((REPO / "lib" / "routing.json").read_text(encoding="utf-8"))
        routing["harness_allowed"]["acme/demo"] = ["agy", "claude"]   # the fixture repo is one of ours
        (self.t / "routing.json").write_text(json.dumps(routing), encoding="utf-8"); os.environ["MODEL_FOR_ROUTING"] = str(self.t / "routing.json")
        self.bin = self.t / "bin"
        self.bin.mkdir()
        self.origin = self.t / "origin.git"
        self.clone = self.t / "clone"
        self.worktrees = self.t / "worktrees"
        self.worktrees.mkdir()

        subprocess.run(["git", "init", "--bare", "-q", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", str(self.clone)], check=True)
        git(self.clone, "config", "user.email", "tester@example.invalid")
        git(self.clone, "config", "user.name", "tester")
        git(self.clone, "checkout", "-q", "-b", "main")
        (self.clone / "AGENTS.md").write_text("# Repo Facts\nAlways run python3 test_app.py.\n", encoding="utf-8")
        (self.clone / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.clone / "test_app.py").write_text(textwrap.dedent("""\
            import unittest
            from app import add

            class AppTest(unittest.TestCase):
                def test_add(self):
                    self.assertEqual(add(1, 2), 3)

            if __name__ == "__main__":
                unittest.main()
        """), encoding="utf-8")
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "-qm", "init")
        git(self.clone, "remote", "add", "origin", str(self.origin))
        git(self.clone, "push", "-q", "-u", "origin", "main")
        self.base_sha = git(self.clone, "rev-parse", "HEAD")

        self.doc_path = self.t / "T-42.md"
        self.doc_path.write_text(make_doc(self.base_sha), encoding="utf-8")

        self.tracker_log = self.t / "tracker.jsonl"
        self.gh_log = self.t / "gh.jsonl"
        self.pr_watch_log = self.t / "pr_watch.jsonl"
        self.runs_file = self.t / "runs.jsonl"
        self.agent_log = self.t / "agent.jsonl"
        self.pr_state_file = self.t / "pr_state.json"
        self.pr_state_file.write_text(json.dumps({"prs": []}), encoding="utf-8")

    def read_jsonl(self, p: Path) -> list:
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def parse_last_json(self, proc: subprocess.CompletedProcess) -> dict:
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        self.assertTrue(lines, f"no stdout lines; stderr={proc.stderr!r}")
        data = json.loads(lines[-1])
        for k in ("task", "status", "step", "pr", "sha", "rounds", "model", "reason"):
            self.assertIn(k, data)
        return data

    def make_fake_tracker(self, *, claim_rc=0, claim_msg="", doc_col="docs/T-42.md", branch="feat/t42-add-multiply", card="", overlay_clone=None, member="") -> Path:
        wt_path = self.worktrees / "t42"
        return write_exe(
            self.bin / "fake-tracker",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, os, subprocess, sys
                from pathlib import Path
                args = sys.argv[1:]
                with open({str(self.tracker_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                cmd = args[0] if args else ""
                if cmd == "list":
                    print(json.dumps([{{"task": "T-42", "title": "Add multiply helper", "status": "Not started", "doc": {doc_col!r}, "branch": ""}}]))
                    sys.exit(0)
                if cmd == "show" and args[1] != "T-42":
                    print(json.dumps({{"task": args[1], "title": "Zero case", "status": "Not started", "columns": [["Acceptance criteria", {member!r}]]}}))
                    sys.exit(0)
                if cmd == "show":
                    edited = Path({str(self.t / "card-edited")!r})
                    print(json.dumps({{"task": "T-42", "title": "Add multiply helper", "status": "Not started", "ready": True,
                                       "columns": [["Task ID", "T-42"], ["Risk", ""], ["Acceptance criteria", {card!r} + (edited.read_text() if edited.exists() else "")]]}}))
                    sys.exit(0)
                if cmd == "projects":
                    print(json.dumps([{{"project": "demo", "code_repo": "acme/demo", "base": "main", "tracker": "acme/tracker/tasks.csv", "paused": False}}]))
                    sys.exit(0)
                if cmd == "claim":
                    if {claim_rc} != 0:
                        print({claim_msg!r}, file=sys.stderr)
                        sys.exit({claim_rc})
                    wt = Path({str(wt_path)!r})
                    repo = Path({str(overlay_clone or self.clone)!r}) if "--repo" in args else Path({str(self.clone)!r})
                    if not wt.exists():
                        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-B", {branch!r}, str(wt), "origin/main"], check=True)
                        subprocess.run(["git", "-C", str(wt), "commit", "-q", "--allow-empty", "-m", "chore(claim): reserve"], check=True)
                        subprocess.run(["git", "-C", str(wt), "push", "-q", "-u", "origin", {branch!r}], check=True)
                    sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
                    print(f"CLAIMED T-42 branch {branch} claim {{sha}} worktree={{wt}} holder=test:1:abc")
                    sys.exit(0)
                print(f"ok {{cmd}}")
                sys.exit(0)
            """),
        )

    def make_fake_gh(self, *, fail_pr_create=False) -> Path:
        return write_exe(
            self.bin / "fake-gh",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, subprocess, sys
                from pathlib import Path
                args = sys.argv[1:]
                with open({str(self.gh_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                st_p = Path({str(self.pr_state_file)!r})
                st = json.loads(st_p.read_text(encoding="utf-8"))
                if len(args) >= 2 and args[0] == "pr" and args[1] == "list":
                    head = args[args.index("--head") + 1] if "--head" in args else ""
                    matches = [p for p in st["prs"] if not head or p["head"] == head]
                    print(json.dumps(matches))
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "create":
                    if {fail_pr_create}:
                        print("boom", file=sys.stderr)
                        sys.exit(1)
                    num = len(st["prs"]) + 10
                    head = args[args.index("--head") + 1]
                    body = args[args.index("--body") + 1]
                    title = args[args.index("--title") + 1]
                    sha = subprocess.check_output(["git", "-C", {str(self.origin)!r}, "rev-parse", f"refs/heads/{{head}}"], text=True).strip()
                    st["prs"].append({{"number": num, "head": head, "headRefOid": sha, "body": body, "title": title}})
                    st_p.write_text(json.dumps(st), encoding="utf-8")
                    print(f"https://github.com/acme/demo/pull/{{num}}")
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "view":
                    num = int(args[2])
                    pr = next((p for p in st["prs"] if p["number"] == num), None)
                    head_sha = subprocess.check_output(["git", "-C", {str(self.origin)!r}, "rev-parse", f"refs/heads/{{pr['head']}}"], text=True).strip() if pr else ""
                    print(json.dumps({{"headRefOid": head_sha, "body": pr["body"] if pr else ""}}))
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "edit" and "--body" in args:
                    pr = next(p for p in st["prs"] if p["number"] == int(args[2]))
                    pr["body"] = args[args.index("--body") + 1]
                    st_p.write_text(json.dumps(st), encoding="utf-8")
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "api" and "/contents/" in args[-1]:
                    print(Path({str(self.doc_path)!r}).read_text(encoding="utf-8"))
                    sys.exit(0)
                print(json.dumps({{"ok": True}}))
                sys.exit(0)
            """),
        )

    def make_fake_pr_watch(self) -> Path:
        return write_exe(
            self.bin / "fake-pr-watch",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, sys
                with open({str(self.pr_watch_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(sys.argv[1:]) + "\\n")
                print("watching")
            """),
        )

    def make_fake_agent_run(self, builder_code: str, reviewer_json: dict | list | None = None) -> Path:
        rev_data = reviewer_json if reviewer_json is not None else {
            "lines": [
                {"id": "D1", "status": "met", "evidence": "app.py:5"},
                {"id": "D2", "status": "met", "evidence": "python3 test_app.py"},
                {"id": "R1", "status": "met", "evidence": "app.py:6"},
                {"id": "C1", "status": "met", "evidence": "app.py:1"},
            ],
            "findings": [],
            "probe": {"command": "python3 test_app.py", "output": "Ran 3 tests\nOK"},  # read only for risky work
        }
        rev_file = self.t / "rev_answers.json"
        rev_list = rev_data if isinstance(rev_data, list) else [rev_data]
        rev_file.write_text(json.dumps(rev_list), encoding="utf-8")
        cnt_file = self.t / "agent_counts.json"
        cnt_file.write_text(json.dumps({"builder": 0, "reviewer": 0}), encoding="utf-8")
        return write_exe(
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
                role = opts["role"]
                d = Path(opts["dir"])
                brief = Path(opts["brief"]).read_text(encoding="utf-8")
                cnt_p = Path({str(cnt_file)!r})
                cnt = json.loads(cnt_p.read_text(encoding="utf-8"))
                cnt[role] += 1
                call_num = cnt[role]
                cnt_p.write_text(json.dumps(cnt), encoding="utf-8")
                with open({str(self.agent_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({{"role": role, "call": call_num, "opts": opts, "brief_len": len(brief), "brief_tail": brief[-400:]}}) + "\\n")
                if role == "reviewer":
                    revs = json.loads(Path({str(rev_file)!r}).read_text(encoding="utf-8"))
                    ans = revs[min(call_num - 1, len(revs) - 1)]
                    print(json.dumps({{
                        "status": "ok", "session_id": f"rev-{{call_num}}", "model": opts["model"],
                        "tokens": {{"in": 80, "out": 30, "cached": 10}}, "seconds": 0.5,
                        "text": json.dumps(ans), "reset_at": None, "error": None,
                    }}))
                    sys.exit(0)
                status = "ok"
                reset_at = None
                err = None
                text = "done"
                model = opts["model"]
                resume = opts.get("resume")
                {textwrap.indent(builder_code, "                ").lstrip()}
                print(json.dumps({{
                    "status": status, "session_id": f"bld-{{model}}", "model": model,
                    "tokens": {{"in": 200, "out": 60, "cached": 20, "cache_write": 90, "cache_write_5m": 70}}, "seconds": 1.2,
                    "text": text, "reset_at": reset_at, "error": err,
                }}))
                sys.exit(0 if status == "ok" else 1)
            """),
        )

    GOOD_BUILD_CODE = textwrap.dedent("""\
        (d / "app.py").write_text(
            "def add(a, b):\\n    return a + b\\n\\n"
            "def multiply(a, b):\\n    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):\\n"
            "        raise TypeError('numeric required')\\n    return a * b\\n",
            encoding="utf-8",
        )
        (d / "test_app.py").write_text(
            "import unittest\\nfrom app import add, multiply\\n\\n"
            "class AppTest(unittest.TestCase):\\n"
            "    def test_add(self):\\n        self.assertEqual(add(1, 2), 3)\\n"
            "    def test_multiply(self):\\n        self.assertEqual(multiply(3, 4), 12)\\n"
            "    def test_multiply_refuses_str(self):\\n"
            "        with self.assertRaises(TypeError):\\n            multiply('x', 2)\\n\\n"
            "if __name__ == '__main__':\\n    unittest.main()\\n",
            encoding="utf-8",
        )
    """)

    def run_build(self, *args, tracker=None, gh=None, agent=None, pr_watch=None, model_for=None, extra_env=None):
        env = os.environ.copy()
        env["AGENT_RUN_BIN"] = str(agent)
        env["BUILD_TASK_STATE_DIR"] = str(self.t / "bt-state")  # a planner marker must not outlive its test
        env["BUILD_TASK_RETRY_WAIT"] = "0"
        env["MODEL_FOR_BIN"] = str(model_for or MODEL_FOR)
        env["TASK_DOC_BIN"] = str(TASK_DOC)
        env["REVIEW_PR_BIN"] = str(REVIEW_PR)
        env["RUNS_BIN"] = str(RUNS)
        env["RUNS_FILE"] = str(self.runs_file)
        env["TRACKER_BIN"] = str(tracker or self.make_fake_tracker())
        env["GH_BIN"] = str(gh or self.make_fake_gh())
        env["PR_WATCH_BIN"] = str(pr_watch or self.make_fake_pr_watch())
        env["BRAIN_CONTEXT_DISABLE"] = "1"  # tests never hit the host's real brain MCP unless opted in
        # Inject fake secrets to prove gate strips them
        env["GH_TOKEN"] = "fake" + "_token_should_not_leak"
        env["MY_API_KEY"] = "fake" + "_key_should_not_leak"
        env["APP_SECRET"] = "fake" + "_secret_should_not_leak"
        # an agy reviewer runs as a sandbox user (T-259): a pass-through sandbox-run and one agy account keep the agy path
        env["SANDBOX_RUN_BIN"] = str(write_exe(self.bin / "rv-sandbox", "#!/bin/sh\nwhile [ \"$1\" != -- ]; do shift; done; shift; exec \"$@\"\n"))
        env["AGENT_ACCOUNTS_BIN"] = str(write_exe(self.bin / "rv-accounts", "#!/bin/sh\necho agy-1\n"))
        full = json.dumps({"state": "ok", "groups": {g: {"weekly": 80, "five_hour": 80} for g in ("gemini", "claude")}})
        env["AGENT_QUOTA_BIN"] = str(write_exe(self.bin / "rv-quota", f"#!/bin/sh\necho '{full}'\n"))  # never the machine's real quota
        env["REVIEW_PR_TMP_ROOT"] = str(self.t / "rv-wt")
        env["REVIEW_PR_STATE_DIR"] = str(self.t / "rv-state")
        (self.t / "no-reuse").write_text("a file, not a folder: no verdict is kept, so every review here is a new one (T-310)")
        env["REVIEW_PR_VERDICT_DIR"] = str(self.t / "no-reuse")
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["python3", str(BUILD_TASK), *args],
            env=env,
            capture_output=True,
            text=True,
        )

    def make_fake_sandbox(self, refuse=False) -> Path:
        """Records each call's options, then runs the command after -- (or refuses like sandbox-run does)."""
        log = self.bin / "sandbox.jsonl"
        body = (
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            f"log = {str(log)!r}\n"
            "a = sys.argv[1:]; i = a.index('--')\n"
            "open(log, 'a').write(json.dumps(a[:i]) + '\\n')\n"
            + ("sys.stderr.write('sandbox-run: cannot grant agy-1 access\\n'); sys.exit(64)\n" if refuse else
               "os.execvp(a[i + 1], a[i + 1:])\n"))
        return write_exe(self.bin / "fake-sandbox", body)

    def test_user_runs_agent_and_every_gate_through_sandbox(self):
        sb = self.make_fake_sandbox()
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), "--user", "agy-1",
                           agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE), extra_env={"SANDBOX_RUN_BIN": str(sb)})
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        calls = self.read_jsonl(self.bin / "sandbox.jsonl")
        self.assertGreaterEqual(len(calls), 2)  # the builder and at least one gate
        for c in calls:
            self.assertEqual(c[:2], ["--user", "agy-1"])
            self.assertEqual(Path(c[c.index("--dir") + 1]).name, Path(self.parse_last_json(p).get("worktree", c[c.index("--dir") + 1])).name)

    def test_sandboxed_gate_installs_online_and_tests_offline(self):
        """T-270: the shared network blocks localhost, so a gate's tests run in a private one; only the install needs the internet."""
        sb = self.make_fake_sandbox()
        write_exe(self.bin / "pnpm", "#!/bin/sh\necho installed\n")
        for gate, want in (("pnpm install --frozen-lockfile && python3 test_app.py", [False, True]),
                           ("python3 test_app.py", [True]),
                           ("pnpm --dir . i && python3 test_app.py", [False, True]),
                           ("CI=1 pnpm install --frozen-lockfile && python3 test_app.py", [False, True]),  # an env prefix is still the leading install
                           ("env CI=1 pnpm install --frozen-lockfile && python3 test_app.py", [False, True]),
                           ("cd . && pnpm install --frozen-lockfile && python3 test_app.py", [False, True]),
                           ("true && pnpm install && python3 test_app.py", [False])):
            with self.subTest(gate=gate):
                (self.bin / "sandbox.jsonl").unlink(missing_ok=True)
                self.doc_path.write_text(make_doc(self.base_sha, gate=gate), encoding="utf-8")
                p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), "--user", "agy-1", "--shadow",
                                   agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                                   extra_env={"SANDBOX_RUN_BIN": str(sb), "PATH": f"{self.bin}:{os.environ['PATH']}"})
                calls = self.read_jsonl(self.bin / "sandbox.jsonl")
                self.assertNotIn("--offline", calls[0], "the model needs the internet")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                gate_calls = [c for c in calls[1:] if c[c.index("--dir") + 1] == calls[0][calls[0].index("--dir") + 1]]
                self.assertEqual(["--offline" in c for c in gate_calls], want, p.stdout + p.stderr)

    def _fake_sandbox_net_bins(self) -> tuple[Path, Path, Path]:
        """Fake ip + pasta binaries for unit-testing sandbox-run without root privileges."""
        log = self.t / "net-calls.jsonl"
        fake_ip = write_exe(self.bin / "fake-ip", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, os, sys
            open({str(log)!r}, "a").write(json.dumps(["ip", *sys.argv[1:]]) + "\\n")
            if os.environ.get("FAKE_IP_FAIL"):
                sys.stderr.write("ip failed\\n")
                sys.exit(1)
        """))
        fake_pasta = write_exe(self.bin / "fake-pasta", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, os, sys
            args = sys.argv[1:]
            open({str(log)!r}, "a").write(json.dumps(["pasta", *args]) + "\\n")
            if os.environ.get("FAKE_PASTA_FAIL"):
                sys.stderr.write("pasta failed\\n")
                sys.exit(1)
            if "--pid" in args:
                p = args[args.index("--pid") + 1]
                open(p, "w").write("999999\\n")
        """))
        return fake_ip, fake_pasta, log

    def test_sandbox_run_offline_swaps_the_ip_filter_for_a_private_network(self):
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        fake_ip, fake_pasta, _ = self._fake_sandbox_net_bins()
        def props(*flags):
            p = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", *flags, "--", "true"], capture_output=True, text=True,
                               env={**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "SANDBOX_IP": str(fake_ip),
                                    "SANDBOX_PASTA": str(fake_pasta), "PATH": f"{me}:{os.environ['PATH']}"})
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout
        on, off = props(), props("--offline")
        self.assertIn("NetworkNamespacePath=/run/netns/sbx-agy-1-", on)
        self.assertIn("IPAddressDeny=", on)
        self.assertNotIn("127.0.0.0/8", on)
        self.assertNotIn("::1/128", on)
        self.assertNotIn("PrivateNetwork", on)
        self.assertIn("PrivateNetwork=yes", off)
        self.assertNotIn("IPAddress", off)
        self.assertNotIn("NetworkNamespacePath=", off)
        for keep in ("MemoryMax=", "NoNewPrivileges=yes", "ProtectSystem=strict", "InaccessiblePaths="):
            self.assertIn(keep, on); self.assertIn(keep, off)

    def test_sandbox_run_online_gives_private_loopback_via_pasta_and_cleans_up(self):
        """T-269 post-PR-#231 raw-line trace (all founderos-jobs friction:env repeats dated >= 2026-12-23):
        | Raw line (date) | Cause | File changed / Owning repo |
        |---|---|---|
        | 2026-12-24 07:54 Workable jobs API throttles IP | External third-party API rate limit (Boundaries: no outbound network beyond loopback) | External / pushkarverma3698/founderos |
        | 2026-12-25 04:46, 04:53 OPENROUTER_API_KEY absent | Intentional secret stripping in lib/adapters/__init__.py & build-task; live LLM timing is post-deploy | By design (claude-agent-setup); card/live check in pushkarverma3698/founderos; lib/builder-rules.md |
        | 2026-12-25 04:46, 06:14, 17:22; 2026-12-26 07:55, 08:43, 10:09 localhost/127.0.0.1 timeout (~10s/test) | Online sandbox shared host netns with IPAddressDeny=127.0.0.0/8; gate_parts missed cd/env prefixes; builder-rules told builders to report blocked tests | claude-agent-setup: routines/bin/sandbox-run, routines/bin/build-task, lib/builder-rules.md |
        | 2026-12-25 06:14; 2026-12-26 08:43 no Chromium / Playwright browser | TemporaryFileSystem=/home /opt hid host browser caches from agy-N | claude-agent-setup: routines/bin/sandbox-run |
        | 2026-12-25 07:59 Branch HEAD lagged origin/beta | Fixed later on 2026-12-25 by PR #251 (T-322 catch_up in routines/bin/build-task) | Already fixed in claude-agent-setup (routines/bin/build-task) |
        | 2026-12-25 16:09, 16:14, 16:26; 2026-12-26 09:29 no ssh/curl/prod DB/Telegram log access | Intentional sandbox boundary (agy-settings.json deny, sandbox-run isolation; Boundaries: no prod DB/network) | By design (claude-agent-setup); prod checks in pushkarverma3698/founderos; lib/builder-rules.md |
        Note: pre-#231 pnpm refusal and node_modules install are covered by lib/adapters/agy-settings.json (PR #211, tested in test_agent_run.py) and gate_parts in routines/bin/build-task.
        Note: routines/lib/routing.json listed in Files does not exist; routing lives at lib/routing.json and needs no change.
        Note: routines/tests/test_claude_login.py adds CLAUDE_LOGIN_AGY_USERS='' so the VPS gate (run-changed.sh, triggered by sandbox-run) is isolated from host /etc/passwd agy-* users."""
        import ipaddress
        resolv_seen = self.t / "resolv-seen.txt"
        fake = write_exe(self.bin / "fake-systemd-run", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import os, sys
            args = sys.argv[1:]
            for a in args:
                print(a)
                if a.startswith("BindReadOnlyPaths=") and "resolv.conf:" in a:
                    src = a.split("=", 1)[1].split(":", 1)[0]
                    open({str(resolv_seen)!r}, "w").write(open(src).read())
            sys.exit(int(os.environ.get("FAKE_SYSTEMD_RC", "0")))
        """))
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        fake_ip, fake_pasta, net_log = self._fake_sandbox_net_bins()
        base_env = {**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "SANDBOX_IP": str(fake_ip),
                    "SANDBOX_PASTA": str(fake_pasta), "PATH": f"{me}:{os.environ['PATH']}"}
        p = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "true"],
                           capture_output=True, text=True, env=base_env)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        ns_line = next((l.split("=", 1)[1] for l in lines if l.startswith("NetworkNamespacePath=")), "")
        self.assertTrue(ns_line.startswith("/run/netns/sbx-agy-1-"), f"missing private netns: {p.stdout}")
        ns_name = Path(ns_line).name
        # Verify pasta flags disable host loopback access and port forwarding, and forward DNS via 198.18.0.53
        calls = self.read_jsonl(net_log)
        self.assertEqual(calls[0], ["ip", "netns", "add", ns_name])
        self.assertEqual(calls[1], ["ip", "-n", ns_name, "link", "set", "lo", "up"])
        pasta_call = calls[2]
        self.assertEqual(pasta_call[0], "pasta")
        for flag in ("--config-net", "--no-map-gw", "--no-splice"):
            self.assertIn(flag, pasta_call)
        self.assertEqual(pasta_call[pasta_call.index("--map-host-loopback") + 1], "none")
        for pf in ("-t", "-u", "-T", "-U"):
            self.assertEqual(pasta_call[pasta_call.index(pf) + 1], "none", f"{pf} must be none")
        self.assertEqual(pasta_call[pasta_call.index("--dns-forward") + 1], "198.18.0.53")
        self.assertEqual(pasta_call[pasta_call.index("--netns") + 1], ns_line)
        # Cleanup deleted the netns and removed temp dir after systemd-run exited
        self.assertEqual(calls[-1], ["ip", "netns", "delete", ns_name])
        self.assertEqual(resolv_seen.read_text(encoding="utf-8").strip(), "nameserver 198.18.0.53")
        resolv_src = next(l.split("=", 1)[1].split(":", 1)[0] for l in lines if l.startswith("BindReadOnlyPaths=") and "resolv.conf:" in l)
        self.assertFalse(Path(resolv_src).exists(), "temp resolv.conf should be cleaned up on exit")
        # Private loopback is allowed while host private/RFC1918/metadata/CGNAT ranges remain denied
        deny_line = next((l.split("=", 1)[1] for l in lines if l.startswith("IPAddressDeny=")), "")
        deny_nets = [ipaddress.ip_network(tok, strict=False) for tok in deny_line.split()]
        def denied(ip_str: str) -> bool:
            ip = ipaddress.ip_address(ip_str)
            return any(ip in n for n in deny_nets)
        for lo_addr in ("127.0.0.1", "127.0.0.53", "::1", "198.18.0.53"):
            self.assertFalse(denied(lo_addr), f"{lo_addr} must work inside private netns")
        for priv_addr in ("10.0.0.1", "172.16.0.1", "172.21.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "fe80::1", "fd00::1"):
            self.assertTrue(denied(priv_addr), f"{priv_addr} must stay denied")
        # Exit code from systemd-run is preserved
        p_rc = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "false"],
                              capture_output=True, text=True, env={**base_env, "FAKE_SYSTEMD_RC": "7"})
        self.assertEqual(p_rc.returncode, 7)
        # Fail closed (exit 64) when pasta fails to start
        p_fail = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "true"],
                                capture_output=True, text=True, env={**base_env, "FAKE_PASTA_FAIL": "1"})
        self.assertEqual(p_fail.returncode, 64)
        self.assertIn("sandbox-run:", p_fail.stderr)

    def test_sandbox_run_exposes_shared_playwright_revisions_without_blocking_install(self):
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        fake_ip, fake_pasta, _ = self._fake_sandbox_net_bins()
        acl_log = self.t / "setfacl.jsonl"
        fake_acl = write_exe(self.bin / "fake-setfacl", textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, sys
            open({str(acl_log)!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")
        """))
        pw = self.t / "ms-playwright"
        (pw / "chromium-1255").mkdir(parents=True)
        (pw / "chromium-1260").mkdir(parents=True)
        user_home = self.t / "agy-1-home"
        # User already installed chromium-1228 and its own chromium-1260: neither should be shadowed
        (user_home / ".cache/ms-playwright/chromium-1228").mkdir(parents=True)
        (user_home / ".cache/ms-playwright/chromium-1228/chrome").write_text("own-1228", encoding="utf-8")
        (user_home / ".cache/ms-playwright/chromium-1260").mkdir(parents=True)
        (user_home / ".cache/ms-playwright/chromium-1260/chrome").write_text("own-1260", encoding="utf-8")
        chrome = self.t / "chrome"
        chrome.mkdir()
        def props(extra):
            p = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "true"],
                               capture_output=True, text=True,
                               env={**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "SANDBOX_IP": str(fake_ip),
                                    "SANDBOX_PASTA": str(fake_pasta), "SANDBOX_SETFACL": str(fake_acl),
                                    "SANDBOX_USER_HOME": str(user_home), "PATH": f"{me}:{os.environ['PATH']}", **extra})
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout
        with_dirs = props({"SANDBOX_PLAYWRIGHT_CACHE": str(pw), "SANDBOX_CHROME_DIR": str(chrome)})
        # Never forces PLAYWRIGHT_BROWSERS_PATH to a read-only dir: ~/.cache/ms-playwright stays writable for playwright install
        self.assertNotIn("PLAYWRIGHT_BROWSERS_PATH=", with_dirs)
        self.assertIn(f"BindReadOnlyPaths={(pw / 'chromium-1255').resolve()}:/home/agy-1/.cache/ms-playwright/chromium-1255", with_dirs)
        # User's own non-empty chromium-1260 and chromium-1228 are not shadowed
        self.assertNotIn("chromium-1260", with_dirs)
        self.assertNotIn("chromium-1228", with_dirs)
        # Shared revision got read+traverse ACL so even a mode-700 claude-agent cache is readable by agy-1
        acl_calls = self.read_jsonl(acl_log)
        self.assertIn(["-R", "-m", "u:agy-1:rX", str((pw / "chromium-1255").resolve())], acl_calls)
        self.assertIn(f"BindReadOnlyPaths={chrome.resolve()}", with_dirs)
        self.assertIn("TemporaryFileSystem=/home /opt", with_dirs)
        without_dirs = props({"SANDBOX_PLAYWRIGHT_CACHE": str(self.t / "missing-pw"), "SANDBOX_CHROME_DIR": str(self.t / "missing-chrome")})
        self.assertNotIn("missing-pw", without_dirs)
        self.assertNotIn("missing-chrome", without_dirs)

    def test_sandbox_run_online_keeps_stdin_never_chowns_home_and_sweeps_killed_runs(self):
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\ncat\n")
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        fake_ip, fake_pasta, net_log = self._fake_sandbox_net_bins()
        netns = self.t / "netns"
        netns.mkdir()
        (netns / "sbx-agy-1-999999999-1").write_text("", encoding="utf-8")  # owner pid is gone (SIGKILLed run)
        (netns / "sbx-agy-2-999999999-1").write_text("", encoding="utf-8")  # another user's: untouched
        p = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "cat"],
                           input="login-code\n", capture_output=True, text=True,
                           env={**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "SANDBOX_IP": str(fake_ip),
                                "SANDBOX_PASTA": str(fake_pasta), "SANDBOX_NETNS_DIR": str(netns),
                                "PATH": f"{me}:{os.environ['PATH']}"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("login-code", p.stdout)  # claude-login writes the agy sign-in code to stdin
        deleted = [c for c in self.read_jsonl(net_log) if c[:2] == ["ip", "netns"] and "delete" in c]
        self.assertIn("sbx-agy-1-999999999-1", [c[-1] for c in deleted])
        self.assertNotIn("sbx-agy-2-999999999-1", [c[-1] for c in deleted])
        src = (BUILD_TASK.parent / "sandbox-run").read_text(encoding="utf-8")
        self.assertNotIn("chown", src)  # root must not follow a builder-planted symlink in its writable home
        self.assertIn("runuser -u", src)

    def test_gate_parts_preserves_cd_prefix_and_handles_env_wrapper(self):
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader
        loader = SourceFileLoader("build_task_gate_mod", str(BUILD_TASK))
        mod = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        with mock.patch.object(mod, "SANDBOX_USER", "agy-1"):
            self.assertEqual(
                mod.gate_parts("cd app && env CI=1 pnpm install --frozen-lockfile && pnpm test"),
                [("cd app && env CI=1 pnpm install --frozen-lockfile", False), ("cd app && pnpm test", True)],
            )
            self.assertEqual(
                mod.gate_parts("cd app && pnpm install --frozen-lockfile && pnpm add foo && pnpm test"),
                [("cd app && pnpm install --frozen-lockfile && pnpm add foo && pnpm test", False)],
            )
            self.assertEqual(
                mod.gate_parts("true && pnpm install && python3 test_app.py"),
                [("true && pnpm install && python3 test_app.py", False)],
            )

    def test_builder_rules_reflects_private_localhost_and_non_friction_prod_boundaries(self):
        rules = BUILDER_RULES.read_text(encoding="utf-8")
        self.assertNotIn("blocks localhost", rules.lower())
        self.assertIn("127.0.0.1", rules)
        self.assertIn("Friction: env:", rules)

    def test_builder_brief_names_each_refused_command_shape_with_its_plain_form(self):
        """T-280: builders lost turns to `&&`/`;` chains, `|| true`, `2>/dev/null`, `$HOME` paths and git grep globs.
        Reads the build-brief.md that build-task writes, so a stale or missing rules file fails here too."""
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=self.CARD), extra_env=self.card_env())
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        brief = (Path(git(self.worktrees / "t42", "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text(encoding="utf-8")
        for shape in ("one command per call", "`&&` and `;` chains", "`|| true`", "`2>/dev/null`", "`$HOME`", '`"$VAR"`',
                      "glob in a `git grep` pathspec", "`git ls-files`"):
            self.assertIn(shape, brief, f"refused shape {shape!r} is not in the brief build-task writes")

    def test_sandbox_run_keeps_private_hub_network_denied_without_mcp_filter(self):
        """Per Decided 2026-12-28: agy cannot filter MCP tools client-side, so agy gets brain reads via
        build-task's brain-context pre-fetch and sandbox-run keeps the private hub network unreachable."""
        import ipaddress
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        fake_ip, fake_pasta, _ = self._fake_sandbox_net_bins()
        p = subprocess.run(["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--", "true"],
                           capture_output=True, text=True,
                           env={**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "SANDBOX_IP": str(fake_ip),
                                "SANDBOX_PASTA": str(fake_pasta), "PATH": f"{me}:{os.environ['PATH']}"})
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        deny_line = next((l.split("=", 1)[1] for l in lines if l.startswith("IPAddressDeny=")), "")
        allow_line = next((l.split("=", 1)[1] for l in lines if l.startswith("IPAddressAllow=")), "")
        deny_nets = [ipaddress.ip_network(tok, strict=False) for tok in deny_line.split()]
        allow_nets = [ipaddress.ip_network(tok, strict=False) for tok in allow_line.split()]
        def allowed(ip_str: str) -> bool:
            ip = ipaddress.ip_address(ip_str)
            return any(ip in n for n in allow_nets) or not any(ip in n for n in deny_nets)
        for addr in ("172.21.0.1", "172.21.0.2", "172.21.0.254", "172.21.1.1"):
            self.assertFalse(allowed(addr), f"{addr} must stay unreachable (allow={allow_line!r}, deny={deny_line!r})")

    def test_sandbox_run_keeps_home_isolated_and_usr_local_bin_readable(self):
        """T-268 (2026-12-30 T-300 gate-round-3.log): scripts' test_no_news_report.py tried to read
        /home/claude-agent/work/claude-agent-setup/routines/bin/claude-routine inside the gate.
        That path is in claude-agent's home and stays hidden by TemporaryFileSystem=/home (no sandbox
        loosening per Boundaries). Owned by the scripts repo: test_no_news_report.py should read
        /usr/local/bin/claude-routine, which setup-claude-routines installs mode 755 (readable here)."""
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        fake_acl = write_exe(self.bin / "fake-setfacl", "#!/bin/sh\nexit 0\n")
        me = write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n").parent
        sb_root = self.t / "sb-work"
        scripts_wt = sb_root / "scripts"
        scripts_wt.mkdir(parents=True)
        p = subprocess.run(
            ["bash", str(BUILD_TASK.parent / "sandbox-run"), "--user", "agy-1", "--dir", str(scripts_wt), "--offline", "--", "true"],
            capture_output=True, text=True,
            env={**os.environ, "SANDBOX_ROOT": str(sb_root), "SANDBOX_SYSTEMD_RUN": str(fake),
                 "SANDBOX_SETFACL": str(fake_acl), "PATH": f"{me}:{os.environ['PATH']}"},
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        tmpfs = next((l.split("=", 1)[1] for l in lines if l.startswith("TemporaryFileSystem=")), "").split()
        inacc = next((l.split("=", 1)[1] for l in lines if l.startswith("InaccessiblePaths=")), "").split()
        binds = [l.split("=", 1)[1] for l in lines if l.startswith(("BindPaths=", "BindReadOnlyPaths="))]
        self.assertIn("/home", tmpfs)
        self.assertFalse(any("claude-agent-setup" in b for b in binds), f"must not bind agent-setup checkout: {binds}")
        self.assertFalse(any("claude-routine" in b for b in binds), f"must not bind checkout claude-routine: {binds}")
        for masked in (*tmpfs, *(x.lstrip("-") for x in inacc)):
            masked_path = masked.split(":", 1)[0]
            self.assertFalse("/usr/local/bin/claude-routine".startswith(masked_path.rstrip("/") + "/") or masked_path == "/usr/local/bin/claude-routine",
                             f"/usr/local/bin/claude-routine must stay readable (masked by {masked!r})")
        # setup-claude-routines installs routines/bin/* (including claude-routine) mode 755 in /usr/local/bin
        setup_text = (REPO / "setup-claude-routines").read_text(encoding="utf-8")
        self.assertIn('put "$m" "/usr/local/bin/$n" "$f"', setup_text)

    def _write_fake_brain_mcp(self) -> Path:
        return write_exe(self.bin / "fake-brain-mcp", textwrap.dedent("""\
            #!/usr/bin/env python3
            import json, os, sys, time
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                req = json.loads(line)
                if req.get("method") == "initialize":
                    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2024-11-05"}}) + "\\n")
                    sys.stdout.flush()
                elif req.get("method") == "tools/call":
                    sleep_s = float(os.environ.get("FAKE_MCP_SLEEP") or 0)
                    if sleep_s > 0:
                        time.sleep(sleep_s)
                    args = req["params"]["arguments"]
                    if os.environ.get("FAKE_MCP_ERROR"):
                        res = {"isError": True, "content": [{"type": "text", "text": "boom"}]}
                    else:
                        n = int(os.environ.get("FAKE_MCP_COUNT") or 5)
                        res = {"content": [{"type": "text", "text": f"Brain memory {i} for {args['project']}"} for i in range(1, n + 1)]}
                    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": res}) + "\\n")
                    sys.stdout.flush()
        """))

    def test_build_task_injects_at_most_5_brain_memories_into_brief(self):
        fake_mcp = self._write_fake_brain_mcp()
        p = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
            extra_env={
                "BRAIN_CONTEXT_DISABLE": "",
                "BRAIN_CONTEXT_BIN": str(BUILD_TASK.parent / "brain-context"),
                "BRAIN_MCP_CMD": f"{sys.executable} {fake_mcp}",
                "FAKE_MCP_COUNT": "8",
            },
        )
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        brief = (Path(git(self.worktrees / "t42", "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text(encoding="utf-8")
        self.assertIn("## Brain context", brief)
        for i in range(1, 6):
            self.assertIn(f"Brain memory {i} for demo", brief)
        for i in range(6, 9):
            self.assertNotIn(f"Brain memory {i} for demo", brief)

    def test_build_task_fail_open_on_dead_or_slow_brain(self):
        def brief_for(mode: str) -> str:
            self.setUp()
            env_override = {"BRAIN_CONTEXT_DISABLE": "", "BRAIN_CONTEXT_BIN": str(BUILD_TASK.parent / "brain-context")}
            if mode == "disabled":
                env_override = {"BRAIN_CONTEXT_DISABLE": "1"}
            elif mode == "missing-mcp":
                env_override["BRAIN_MCP_CMD"] = "/nonexistent/founderos-brain-mcp"
            else:
                fake_mcp = self._write_fake_brain_mcp()
                env_override["BRAIN_MCP_CMD"] = f"{sys.executable} {fake_mcp}"
                if mode == "error-mcp":
                    env_override["FAKE_MCP_ERROR"] = "1"
                elif mode == "slow-mcp":
                    env_override["FAKE_MCP_SLEEP"] = "5"
                    env_override["BRAIN_CONTEXT_TIMEOUT"] = "0.5"
            t0 = time.monotonic()
            p = self.run_build(
                "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
                agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                extra_env=env_override,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(p.returncode, 0, f"mode={mode} stdout={p.stdout}\nstderr={p.stderr}")
            if mode == "slow-mcp":
                self.assertLess(elapsed, 4.5, f"slow brain stalled build for {elapsed:.2f}s")
            return (Path(git(self.worktrees / "t42", "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text(encoding="utf-8")

        base_brief = brief_for("disabled")
        self.assertNotIn("Brain context", base_brief)

        for mode in ("missing-mcp", "error-mcp", "slow-mcp"):
            with self.subTest(mode=mode):
                got = brief_for(mode)
                self.assertEqual(re.sub(r"base: \w+", "base: X", got), re.sub(r"base: \w+", "base: X", base_brief))
                self.assertNotIn("Brain context", got)

    def test_sandbox_refusal_means_the_build_does_not_start(self):
        sb = self.make_fake_sandbox(refuse=True)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), "--user", "agy-1",
                           agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE), extra_env={"SANDBOX_RUN_BIN": str(sb)})
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("sandbox refused", self.parse_last_json(p)["reason"])
        self.assertEqual(json.loads((self.bin / "fake-gh-state.json").read_text())["prs"] if (self.bin / "fake-gh-state.json").exists() else [], [])

    def test_user_must_be_a_builder_account(self):
        p = self.run_build("T-42", "--project", "demo", "--user", "root", agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE))
        self.assertEqual(p.returncode, 2)
        self.assertIn("--user must be agy-N", p.stderr)

    def test_straight_pass_and_body_missing_and_gate_env(self):
        # Gate also checks that secrets are stripped from env
        gate_cmd = 'python3 -c "import os, sys; bad=[k for k in os.environ if k.endswith((\'_TOKEN\',\'_KEY\',\'_SECRET\')) or k==\'GH_TOKEN\']; sys.exit(1 if bad else 0)" && python3 test_app.py'
        self.doc_path.write_text(make_doc(self.base_sha, gate=gate_cmd), encoding="utf-8")
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        out = self.parse_last_json(p)
        self.assertEqual(out["task"], "T-42")
        self.assertEqual(out["status"], "pass")
        self.assertEqual(out["pr"], 10)
        self.assertEqual(out["rounds"], 1)

        # Check PR body passes policy.body_missing on a task-line repo
        prs = json.loads(self.pr_state_file.read_text(encoding="utf-8"))["prs"]
        self.assertEqual(len(prs), 1)
        body = prs[0]["body"]
        self.assertTrue(body.startswith("Closes T-42"))
        with mock.patch.object(tg_policy, "TASK_LINE_REPOS", ("acme/demo",)):
            self.assertEqual(tg_policy.body_missing("acme/demo", body), [], f"PR body failed body_missing:\n{body}")
        self.assertRegex(body, r"(?m)^Checked first: this adds no new code file\.$")
        self.assertIn("Verify after deploy:", body)

        # Check pr-watch handed off, tracker built/reviewed recorded, runs ledger recorded
        pw = self.read_jsonl(self.pr_watch_log)
        self.assertEqual(len(pw), 1)
        self.assertEqual(pw[0][:4], ["add", "10", "-R", "acme/demo"])
        tcalls = self.read_jsonl(self.tracker_log)
        built_calls = [c for c in tcalls if c and c[0] == "built"]
        rev_calls = [c for c in tcalls if c and c[0] == "reviewed"]
        self.assertTrue(built_calls, f"missing tracker built: {tcalls}")
        self.assertIn("agy/helium-high@", built_calls[0][built_calls[0].index("--agent") + 1])
        self.assertTrue(rev_calls, f"missing tracker reviewed: {tcalls}")
        self.assertIn("agy/claude-opus-5-5-high@", rev_calls[0][rev_calls[0].index("--agent") + 1])
        runs_rows = self.read_jsonl(self.runs_file)
        steps = {r.get("step") for r in runs_rows}
        self.assertTrue({"build", "gate", "review"}.issubset(steps), f"runs steps={steps}")
        built = next(r for r in runs_rows if r.get("step") == "build")
        self.assertEqual((built.get("tokens_cache_write"), built.get("tokens_cache_write_5m")), (90, 70))  # T-363

    def friction_rows(self):
        return [r for r in self.read_jsonl(self.runs_file) if r.get("step") == "friction"]

    def test_friction_lines_become_ledger_rows(self):
        code = self.GOOD_BUILD_CODE + 'text = "done\\nFriction: guard: token-guard refused sed -n 1,400p\\nFriction: weird: a tool was slow\\nFriction: doc: Files list missed a caller\\nFriction: env: a fourth line"\n'
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = self.friction_rows()
        self.assertEqual([r["kind"] for r in rows], ["guard", "other", "doc"], "only the first 3 are stored")
        self.assertEqual(rows[0]["why"], "token-guard refused sed -n 1,400p")
        self.assertEqual((rows[0]["task"], rows[0]["project"], rows[0]["tokens_in"], rows[0]["tokens_out"]), ("T-42", "demo", 0, 0))
        self.assertTrue(rows[0]["harness"] and rows[0]["model"])

    def test_friction_with_a_secret_is_dropped_and_logged(self):
        secret = "ghp_" + "a1B2c3D4e5F6g7H8"
        code = self.GOOD_BUILD_CODE + f'text = "Friction: env: token {secret} leaked\\nFriction: test: slow suite"\n'
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([r["kind"] for r in self.friction_rows()], ["test"])
        self.assertIn("friction dropped: secret", p.stderr)
        self.assertNotIn(secret, self.runs_file.read_text())

    def test_shadow_still_writes_friction_rows(self):
        code = self.GOOD_BUILD_CODE + 'text = "Friction: tool: one\\nFriction: flaky: two"\n'
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--shadow", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([r["kind"] for r in self.friction_rows()], ["tool", "flaky"])

    def checked_first_run(self, text):
        code = self.GOOD_BUILD_CODE + '(d / "helper.py").write_text("X = 1\\n")\n' + text
        self.agent_log.unlink(missing_ok=True)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        return len(calls), json.loads(self.pr_state_file.read_text(encoding="utf-8"))["prs"][0]["body"], p

    def test_checked_first_line_goes_into_the_body(self):
        n, body, _ = self.checked_first_run('text = "done\\n**Checked first:** grep helper: none"\n')
        self.assertEqual(n, 1)
        self.assertRegex(body, r"(?m)^Checked first: grep helper: none$")

    def test_new_code_file_without_checked_first_is_asked_for_once(self):
        n, body, p = self.checked_first_run("")
        self.assertEqual(n, 2, "asked once, then shipped")
        self.assertEqual(self.parse_last_json(p)["rounds"], 2)
        self.assertIn("NOT STATED by the builder", body)
        self.assertNotRegex(body, r"(?mi)^\s*checked first\s*:", "the repo's own check must stay red")

    def test_checked_first_with_a_secret_stays_out_of_the_body(self):
        secret = "ghp_" + "a1B2c3D4e5F6g7H8"
        _, body, _ = self.checked_first_run(f'text = "Checked first: token {secret}"\n')
        self.assertNotIn(secret, body)

    def test_file_merged_in_from_the_base_is_not_this_builds_new_file(self):
        other = self.t / "other_clone"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(self.origin), str(other)], check=True)
        git(other, "config", "user.email", "other@example.invalid"); git(other, "config", "user.name", "other")
        code = self.GOOD_BUILD_CODE + textwrap.dedent(f"""
            import subprocess
            (Path({str(other)!r}) / "upstream.py").write_text("Y = 1\\n")
            for c in (["add", "upstream.py"], ["commit", "-qm", "upstream"], ["push", "-q", "origin", "main"]):
                subprocess.run(["git", "-C", {str(other)!r}, *c], check=True)
        """)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, p.stderr)
        body = json.loads(self.pr_state_file.read_text(encoding="utf-8"))["prs"][0]["body"]
        self.assertRegex(body, r"(?m)^Checked first: this adds no new code file\.$")
        self.assertNotIn("upstream.py", body)

    def test_checked_first_forms_and_a_secret_past_the_cut(self):
        ns = runpy.run_path(str(BUILD_TASK), run_name="build_task")
        for line in ("**Checked first**: grep x: none", "`Checked first: grep x: none`", "- Checked first: grep x: none"):
            self.assertEqual(ns["checked_first"](line), "grep x: none", line)
        self.assertEqual(ns["checked_first"]("Checked first: " + "a" * 592 + " ghp_" + "a1B2c3D4e5F6g7H8"), "")

    def test_fixture_and_golden_data_count_as_tests_not_source(self):
        is_test = runpy.run_path(str(BUILD_TASK), run_name="build_task")["is_test_file"]
        for rel in ("claude-remote-hooks/testdata/token-guard.golden", "app/fixtures/users.json", "web/__fixtures__/a.json",
                    "web/__snapshots__/a.txt", "x/golden/out.txt", "web/a.test.js.snap", "cases/out.golden"):
            self.assertTrue(is_test(rel), rel)
        for rel in ("lib/data.py", "routines/bin/build-task", "src/data.json"):
            self.assertFalse(is_test(rel), rel)

    def test_part_of_body_when_live_checks_present(self):
        rev_live = {
            "lines": [
                {"id": "D1", "status": "met", "evidence": "app.py:5"},
                {"id": "D2", "status": "not_proven", "evidence": "needs prod check"},
                {"id": "R1", "status": "met", "evidence": "app.py:6"},
                {"id": "C1", "status": "met", "evidence": "app.py:1"},
            ],
            "findings": [],
        }
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=rev_live)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        body = json.loads(self.pr_state_file.read_text(encoding="utf-8"))["prs"][0]["body"]
        self.assertTrue(body.startswith("Part of T-42"))
        self.assertIn("Left:", body)
        self.assertIn("Real path:", body)
        self.assertEqual(body.count("Verify after deploy:"), 1)  # already named by build-task: not written twice
        self.assertIn("Verify after deploy: Real path:", body)
        with mock.patch.object(tg_policy, "TASK_LINE_REPOS", ("acme/demo",)):
            self.assertEqual(tg_policy.body_missing("acme/demo", body), [])

    def test_gate_does_not_see_the_dispatchers_model_settings(self):
        # build-dispatch passes these to its builds; a repo's own tests that read them then failed on good code.
        gate = 'test -z "${MODEL_FOR_HARNESS:-}${AGENT_ACCOUNT_FIRST:-}${MODEL_FOR_OUT_GROUPS:-}${MODEL_FOR_REPO:-}" && python3 test_app.py'
        self.doc_path.write_text(make_doc(self.base_sha, gate=gate), encoding="utf-8")
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude", "AGENT_ACCOUNT_FIRST": "alt2", "MODEL_FOR_OUT_GROUPS": "gemini"}):
            p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE))
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        self.assertEqual(self.parse_last_json(p)["status"], "pass")

    def test_a_repo_routing_does_not_name_is_built_and_reviewed_by_claude_only(self):
        with mock.patch.dict(os.environ, {"MODEL_FOR_ROUTING": str(REPO / "lib" / "routing.json")}):   # the real list: no acme/demo in it
            p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE))
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        rows = [json.loads(l) for l in self.runs_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({r["harness"] for r in rows if r["step"] in ("build", "review")}, {"claude"}, rows)

    def test_red_gate_fixed_in_round_2(self):
        code = textwrap.dedent("""\
            if call_num == 1:
                (d / "app.py").write_text("def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return 0\\n")
                (d / "test_app.py").write_text(
                    "import unittest\\nfrom app import add, multiply\\n"
                    "class AppTest(unittest.TestCase):\\n"
                    "    def test_add(self): self.assertEqual(add(1, 2), 3)\\n"
                    "    def test_multiply(self): self.assertEqual(multiply(3, 4), 12)\\n"
                    "if __name__ == '__main__': unittest.main()\\n"
                )
            else:
                (d / "app.py").write_text(
                    "def add(a, b):\\n    return a + b\\n\\n"
                    "def multiply(a, b):\\n    if not isinstance(a, (int, float)): raise TypeError('bad')\\n    return a * b\\n"
                )
        """)
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.parse_last_json(p)
        self.assertEqual(out["rounds"], 2)
        acalls = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(len(acalls), 2)
        self.assertEqual(acalls[1]["opts"].get("resume"), "bld-gemini-helium-high")
        self.assertIn("AssertionError", acalls[1]["brief_tail"])

    def test_two_reds_then_next_model(self):
        code = textwrap.dedent("""\
            if model == "gemini-helium-high":
                (d / "app.py").write_text("def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return -1\\n")
                (d / "test_app.py").write_text(
                    "import unittest\\nfrom app import add, multiply\\n"
                    "class AppTest(unittest.TestCase):\\n"
                    "    def test_add(self): self.assertEqual(add(1, 2), 3)\\n"
                    "    def test_multiply(self): self.assertEqual(multiply(3, 4), 12)\\n"
                    "if __name__ == '__main__': unittest.main()\\n"
                )
            else:
                (d / "app.py").write_text(
                    "def add(a, b):\\n    return a + b\\n\\n"
                    "def multiply(a, b):\\n    if not isinstance(a, (int, float)): raise TypeError('bad')\\n    return a * b\\n"
                )
        """)
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.parse_last_json(p)
        self.assertEqual(out["model"], "gemini-4-neon-high")
        acalls = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        helium_calls = [c for c in acalls if c["opts"]["model"] == "gemini-helium-high"]
        neon_calls = [c for c in acalls if c["opts"]["model"] == "gemini-4-neon-high"]
        self.assertEqual(len(helium_calls), 2, f"two tries for the first model, got {len(helium_calls)}")
        self.assertEqual(len(neon_calls), 1)
        self.assertIsNone(neon_calls[0]["opts"].get("resume"))
        self.assertIn("AssertionError", neon_calls[0]["brief_tail"], "the next model must be told what failed")
        self.assertGreater(neon_calls[0]["brief_len"], helium_calls[0]["brief_len"], "and get the whole task")
        writes = [c[0] for c in self.read_jsonl(self.tracker_log) if c[0] in ("built", "reviewed", "note", "beat")]
        self.assertEqual(writes, ["built", "built", "reviewed", "beat"], "the tracker gets the outcome once, one entry per model that built, then the hand-over beat")

    def test_all_models_exhausted_goes_back_to_planner(self):
        bad_code = textwrap.dedent("""\
            (d / "app.py").write_text("def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return -999\\n")
            (d / "test_app.py").write_text(
                "import unittest\\nfrom app import add, multiply\\n"
                "class AppTest(unittest.TestCase):\\n"
                "    def test_add(self): self.assertEqual(add(1, 2), 3)\\n"
                "    def test_multiply(self): self.assertEqual(multiply(3, 4), 12)\\n"
                "if __name__ == '__main__': unittest.main()\\n"
            )
        """)
        agent = self.make_fake_agent_run(bad_code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 5, f"expected exit 5 back to planner: {p.stdout} {p.stderr}")
        models = [c["opts"]["model"] for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(models, ["gemini-helium-high"] * 2 + ["gemini-4-neon-high", "claude-sonnet-5-5-medium", "sonnet"], "one more build per extra model in the chain")
        tcalls = self.read_jsonl(self.tracker_log)
        self.assertFalse(any(c and c[0] == "block" for c in tcalls), "tracker block must NOT be called")
        note_calls = [c for c in tcalls if c and c[0] == "note"]
        rel_calls = [c for c in tcalls if c and c[0] == "release"]
        self.assertTrue(note_calls and "back to the planner:" in " ".join(note_calls[0]))
        st = json.loads(next(self.clone.glob(".git/worktrees/*/build-task.json")).read_text(encoding="utf-8"))
        self.assertEqual((st["model"], st["feedback"], st["tries"]), (None, None, 0), "a revised doc starts over")
        self.assertTrue(rel_calls)

    def test_a_secret_hit_gets_one_retry_and_the_next_build_can_pass(self):
        code = textwrap.dedent("""\
            tok = "gh" + "p_" + "A" * 36
            seen = (d / "app.py").read_text()
            (d / "app.py").write_text((f"TOKEN = '{tok}'\\n" if "TOKEN" not in seen else "") + "def add(a, b): return a + b\\ndef multiply(a, b): return a * b\\n")
            (d / "test_app.py").write_text("import unittest\\nfrom app import add, multiply\\nclass AppTest(unittest.TestCase):\\n    def test_add(self): self.assertEqual(add(1, 2), 3)\\n    def test_multiply(self): self.assertEqual(multiply(3, 4), 12)\\n")
        """)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}")
        self.assertEqual(len([c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]), 2)

    def test_a_secret_the_builder_committed_stops_even_after_the_tree_is_clean(self):
        code = textwrap.dedent("""\
            import subprocess
            tok = "gh" + "p_" + "A" * 36
            g = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True)
            (d / "leak.txt").write_text(tok + "\\n"); g("add", "leak.txt"); g("commit", "-qm", "wip"); g("rm", "-q", "leak.txt"); g("commit", "-qm", "undo")
        """) + self.GOOD_BUILD_CODE
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 5, f"{p.stdout}\n{p.stderr}")
        self.assertIn("secret", self.parse_last_json(p)["reason"])

    def test_a_secret_in_a_merge_commit_or_a_commit_message_stops(self):
        for hide in ('g("checkout","-qb","side"); g("commit","-qm","s","--allow-empty"); g("checkout","-q","-"); g("merge","-q","--no-ff","--no-commit","side"); (d/"leak.txt").write_text(tok); g("add","leak.txt"); g("commit","-qm","m"); g("rm","-q","leak.txt"); g("commit","-qm","undo")',
                     'g("commit","-qm",tok,"--allow-empty")'):
            self.worktrees_reset()
            code = 'import subprocess\ntok = "gh" + "p_" + "A" * 36\ng = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True)\n' + hide + "\n" + self.GOOD_BUILD_CODE
            p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(code))
            self.assertIn("secret", self.parse_last_json(p)["reason"], p.stdout + p.stderr)

    def test_the_failure_line_copies_no_log_text_but_the_command_and_test_names(self):
        log = self.t / "gate.log"
        log.write_text("Error: password=hunter2 for a@b.co\nFAIL: test_login (x.Y)\nAssertionError: 'hunter2'\n", encoding="utf-8")
        line = self.load_build_task().last_failure(False, log, "Gate failed.", [("python3 t.py", 1)])
        self.assertIn("test_login", line); self.assertIn("python3 t.py", line)
        self.assertNotIn("hunter2", line); self.assertNotIn("a@b.co", line)
        self.assertNotIn("hunter2", self.load_build_task().last_failure(True, log, 'Review fail. Findings: [{"problem": "hunter2"}]', []))

    def test_the_exhausted_note_says_which_check_failed_last(self):
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run("pass\n"))
        self.assertEqual(p.returncode, 5, f"{p.stdout}\n{p.stderr}")
        self.assertIn("changing any file", self.parse_last_json(p)["reason"])

    def test_own_checks_stop_weakened_secret_deleted_outside(self):
        # 1. Weakened test (fewer assertions / new skip)
        weak_code = textwrap.dedent("""\
            (d / "app.py").write_text("def add(a, b): return a + b\\ndef multiply(a, b): return a * b\\n")
            (d / "test_app.py").write_text(
                "import unittest\\nclass AppTest(unittest.TestCase):\\n"
                "    @unittest.skip('later')\\n    def test_add(self): self.assertEqual(1, 1)\\n"
                "if __name__ == '__main__': unittest.main()\\n"
            )
        """)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(weak_code))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("weakened_test", self.parse_last_json(p)["reason"])

        # 2. Secret-looking string (constructed dynamically so test file holds no token literal)
        sec_code = textwrap.dedent("""\
            tok = "gh" + "p_" + "A" * 36
            (d / "app.py").write_text(f"TOKEN = '{tok}'\\ndef add(a, b): return a + b\\ndef multiply(a, b): return a * b\\n")
        """)
        self.worktrees_reset()
        p2 = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(sec_code))
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("secret", self.parse_last_json(p2)["reason"])

        # 3. Deleted test file
        del_code = textwrap.dedent("""\
            (d / "test_app.py").unlink()
            (d / "app.py").write_text("def add(a, b): return a + b\\ndef multiply(a, b): return a * b\\n")
        """)
        self.doc_path.write_text(make_doc(self.base_sha, gate="python3 -c 'import app; assert app.add(1,2)==3'"), encoding="utf-8")
        self.worktrees_reset()
        p3 = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(del_code))
        self.assertNotEqual(p3.returncode, 0)
        self.assertIn("deleted_test", self.parse_last_json(p3)["reason"])

        # 4. A risky file outside doc Files -> goes back to builder ONCE, then stops (T-254: other files are allowed)
        out_code = self.GOOD_BUILD_CODE + '\n(d / "auth_stray.py").write_text("x = 1\\n")\n'
        self.doc_path.write_text(make_doc(self.base_sha), encoding="utf-8")
        self.worktrees_reset()
        self.agent_log.unlink(missing_ok=True)
        p4 = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(out_code))
        self.assertNotEqual(p4.returncode, 0)
        self.assertIn("outside_files", self.parse_last_json(p4)["reason"])
        bcalls = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(len(bcalls), 2, f"outside_files must retry once then stop, got {len(bcalls)} builder calls")

    def worktrees_reset(self):
        wt = self.worktrees / "t42"
        if wt.exists():
            subprocess.run(["git", "-C", str(self.clone), "worktree", "remove", "--force", str(wt)], check=True)
        subprocess.run(["git", "-C", str(self.clone), "branch", "-D", "feat/t42-add-multiply"], capture_output=True)
        subprocess.run(["git", "-C", str(self.origin), "branch", "-D", "feat/t42-add-multiply"], capture_output=True)

    def test_size_limit_counts_source_not_tests_or_locks(self):
        """T-322: four finished builds were thrown away because their tests were counted."""
        mod = self.load_build_task()
        def verdict(src, tests, lock=0):
            for name, n in (("app.py", src), ("test_big.py", tests), ("package-lock.json", lock)):
                (self.clone / name).write_text("".join(f"x{i} = {i}\n" for i in range(n)) if name != "app.py" else
                                               "def add(a, b):\n    return a + b\n" + "".join(f"x{i} = {i}\n" for i in range(n)))
            return mod.check_diff(self.clone, self.base_sha, ["app.py", "package-lock.json"], mod.temp_snapshot(self.clone)[0])
        self.assertEqual(verdict(336, 865, 9000), (None, ""))
        self.assertEqual(verdict(801, 0), ("diff_too_large", "801 changed source lines exceeds 800"))
        self.assertEqual(verdict(700, 1801), ("diff_too_large", "2501 changed lines with tests exceeds 2500"))

    def test_a_resumed_branch_is_brought_up_to_its_base_with_its_uncommitted_work(self):
        """T-322: T-116 failed its gate on a test the base had already fixed."""
        mod = self.load_build_task()
        wt = self.worktrees / "old"
        git(self.clone, "worktree", "add", "-q", "-b", "feat/old", str(wt), "origin/main")
        (wt / "app.py").write_text("def add(a, b):\n    return a + b\n\nHALF = 1\n")
        (wt / "new.py").write_text("NEW = 1\n")
        self.assertEqual(mod.catch_up(wt, "main"), "")   # already up to date
        (self.clone / "fixed.py").write_text("FIXED = 1\n")
        git(self.clone, "add", "fixed.py"); git(self.clone, "commit", "-qm", "fix on base"); git(self.clone, "push", "-q", "origin", "main")
        self.assertEqual(mod.catch_up(wt, "main"), "brought up to origin/main")
        self.assertTrue((wt / "fixed.py").is_file())
        self.assertIn("HALF", (wt / "app.py").read_text()); self.assertTrue((wt / "new.py").is_file())
        # a conflict with uncommitted work, then with an untracked file: nothing in the tree changes
        for name in ("app.py", "new.py"):
            (self.clone / name).write_text("OTHER = 2\n")
            git(self.clone, "add", name); git(self.clone, "commit", "-qm", f"other {name}"); git(self.clone, "push", "-q", "origin", "main")
            head, status = git(wt, "rev-parse", "HEAD"), git(wt, "status", "--porcelain")
            self.assertIn("not brought up to origin/main", mod.catch_up(wt, "main"))
            self.assertEqual((git(wt, "rev-parse", "HEAD"), git(wt, "status", "--porcelain")), (head, status))
            self.assertIn("HALF", (wt / "app.py").read_text())
        self.assertEqual(git(self.clone, "stash", "list"), "")

    def test_kill_after_push_and_rerun_opens_no_second_pr(self):
        # First run fails on gh pr create (simulating kill right after push)
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p1 = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=self.make_fake_gh(fail_pr_create=True),
        )
        self.assertNotEqual(p1.returncode, 0)
        # Verify state saved with step == "push"
        wt = self.worktrees / "t42"
        gd = Path(git(wt, "rev-parse", "--git-dir"))
        if not gd.is_absolute():
            gd = (wt / gd).resolve()
        st = json.loads((gd / "build-task.json").read_text(encoding="utf-8"))
        self.assertEqual(st["step"], "push")
        self.assertTrue(st["shas"].get("pushed"))

        # Second run resumes from push -> opens PR #10 without re-claiming or rebuilding
        self.tracker_log.unlink()
        self.agent_log.unlink()
        p2 = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=self.make_fake_gh(fail_pr_create=False),
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(self.parse_last_json(p2)["pr"], 10)
        tcalls2 = self.read_jsonl(self.tracker_log)
        self.assertFalse(any(c and c[0] == "claim" for c in tcalls2), "must not claim twice on resume")
        self.assertEqual(self.read_jsonl(self.agent_log), [], "must not rebuild or re-review identical tree on resume")

        # Third run (already has PR #10) must NOT open a second PR
        p3 = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=self.make_fake_gh(fail_pr_create=False),
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        prs = json.loads(self.pr_state_file.read_text(encoding="utf-8"))["prs"]
        self.assertEqual(len(prs), 1, f"expected exactly 1 PR, got {prs}")

    # Moves origin/main on once, right after the first builder run, so the merge changes the reviewed tree. The gate is red
    # while main's marker is there and the builder has not answered it.
    MARKER_GATE = "python3 test_app.py && if [ -f main-moved ] && [ ! -f repaired.md ]; then echo RED-AFTER-MERGE; exit 1; fi"

    def base_moves(self, name="main-moved", *, repair=""):
        other = self.t / "other_clone"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(self.origin), str(other)], check=True)
        git(other, "config", "user.email", "other@example.invalid"); git(other, "config", "user.name", "other")
        return self.GOOD_BUILD_CODE + textwrap.dedent(f"""
            import subprocess
            o = Path({str(other)!r})
            if not (o / {name!r}).exists():
                (o / {name!r}).write_text("upstream change\\n")
                subprocess.run(["git", "-C", str(o), "add", "-A"], check=True)
                subprocess.run(["git", "-C", str(o), "commit", "-qm", "upstream"], check=True)
                subprocess.run(["git", "-C", str(o), "push", "-q", "origin", "main"], check=True)
            else:
                {repair or "pass"}
        """)

    def build_42(self, agent, *, gate="python3 test_app.py"):
        self.doc_path.write_text(make_doc(self.base_sha, gate=gate), encoding="utf-8")
        return self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)

    def roles(self, role):
        return [c for c in self.read_jsonl(self.agent_log) if c["role"] == role]

    REV_FAIL = {
        "lines": [{"id": "D1", "status": "not_met", "evidence": "app.py:5"}, {"id": "D2", "status": "met", "evidence": "python3 test_app.py"},
                  {"id": "R1", "status": "met", "evidence": "app.py:6"}, {"id": "C1", "status": "met", "evidence": "app.py:1"}],
        "findings": [{"severity": "blocker", "file": "app.py", "line": 5, "problem": "broken after merge", "scenario": "x"}],
    }
    REV_PASS = {"lines": [{**l, "status": "met"} for l in REV_FAIL["lines"]], "findings": []}

    def test_red_gate_after_the_base_merge_gets_one_more_round_and_ships(self):
        # T-333: this exited 1 (failed:died), three times, and the row was skipped for good
        p = self.build_42(self.make_fake_agent_run(self.base_moves(repair="(d / 'repaired.md').write_text('x\\n')")), gate=self.MARKER_GATE)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = self.parse_last_json(p)
        self.assertEqual((out["status"], out["rounds"], out["pr"]), ("pass", 2, 10))
        wt = self.worktrees / "t42"
        fb = (Path(git(wt, "rev-parse", "--path-format=absolute", "--git-dir")) / "feedback-2.md").read_text()
        self.assertIn("RED-AFTER-MERGE", fb)
        self.assertIn("multiply", fb, "the repair round gets the whole brief")
        self.assertEqual(git(wt, "diff", "--name-only", "origin/main...HEAD").split(), ["app.py", "repaired.md", "test_app.py"])
        self.assertEqual(len([l for l in p.stdout.splitlines() if l.startswith('{"task"')]), 1, "one result line")

    def base_conflicts(self, *, resolve=True):
        """The base moves app.py on the first builder run, so merging it in conflicts. The second run resolves (or leaves markers)."""
        other = self.t / "other_clone"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(self.origin), str(other)], check=True)
        git(other, "config", "user.email", "other@example.invalid"); git(other, "config", "user.name", "other")
        second_code = self.GOOD_BUILD_CODE if resolve else "(d / 'app.py').write_text('<<<<<<< HEAD\\nx\\n=======\\ny\\n>>>>>>> origin/main\\n')"
        push = ('(o / "moved").write_text("1\\n")\n(o / "app.py").write_text("def add(a, b):\\n    return a - b\\n")\n'
                'subprocess.run(["git", "-C", str(o), "add", "-A"], check=True)\n'
                'subprocess.run(["git", "-C", str(o), "commit", "-qm", "upstream"], check=True)\n'
                'subprocess.run(["git", "-C", str(o), "push", "-q", "origin", "main"], check=True)\n')
        ind = lambda t: textwrap.indent(t, "    ")
        return f"import subprocess\no = Path({str(other)!r})\nif not (o / 'moved').exists():\n" + ind(self.GOOD_BUILD_CODE) + ind(push) + "else:\n" + ind(second_code) + "\n"

    def test_a_base_merge_conflict_gets_one_resolution_round_and_ships(self):
        # T-345: this exited 1 (failed:died) and dispatch restarted it 14 times
        p = self.build_42(self.make_fake_agent_run(self.base_conflicts()))
        self.assertNotEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.roles("builder")), 2, "exactly one resolution round" + p.stderr + "".join(f.read_text() for f in sorted(Path(git(self.worktrees / "t42", "rev-parse", "--path-format=absolute", "--git-dir")).glob("feedback-*.md"))[-1:]))
        gd = Path(git(self.worktrees / "t42", "rev-parse", "--path-format=absolute", "--git-dir"))
        self.assertIn("app.py", (gd / "feedback-2.md").read_text())

    def test_an_unresolved_base_merge_conflict_goes_to_the_planner_with_the_paths(self):
        p = self.build_42(self.make_fake_agent_run(self.base_conflicts(resolve=False)))
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertIn("app.py", self.parse_last_json(p)["reason"])
        self.assertEqual(len(self.roles("builder")), 2)
        self.assertFalse(any(c[:2] == ["pr", "create"] for c in self.read_jsonl(self.gh_log)))

    def test_still_red_after_the_repair_round_goes_to_the_planner_not_a_death(self):
        p = self.build_42(self.make_fake_agent_run(self.base_moves()), gate=self.MARKER_GATE)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertIn("after merging origin/main", self.parse_last_json(p)["reason"])
        self.assertEqual(len(self.roles("builder")), 2, "exactly one repair round")
        self.assertFalse(any(c[:2] == ["pr", "create"] for c in self.read_jsonl(self.gh_log)))

    def test_failed_review_after_the_base_merge_goes_back_with_the_findings(self):
        p = self.build_42(self.make_fake_agent_run(self.base_moves("README.md"), reviewer_json=[self.REV_PASS, self.REV_FAIL, self.REV_PASS]))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((len(self.roles("builder")), len(self.roles("reviewer"))), (2, 3), "reviewed again when the merge changed the tree")
        gd = Path(git(self.worktrees / "t42", "rev-parse", "--path-format=absolute", "--git-dir"))
        self.assertIn("broken after merge", (gd / "feedback-2.md").read_text())

    def test_a_review_that_fails_again_after_the_repair_posts_no_approve(self):
        p = self.build_42(self.make_fake_agent_run(self.base_moves("README.md"), reviewer_json=[self.REV_PASS, self.REV_FAIL, self.REV_FAIL]))
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertEqual(len(self.roles("reviewer")), 3)
        gh_calls = self.read_jsonl(self.gh_log)
        self.assertFalse(any("APPROVE" in " ".join(c) for c in gh_calls), f"stale APPROVE must not be posted: {gh_calls}")

    def test_a_run_killed_between_the_base_merge_and_its_gate_still_runs_that_gate(self):
        agent = self.make_fake_agent_run(self.base_moves(repair="(d / 'repaired.md').write_text('x\\n')"))
        self.doc_path.write_text(make_doc(self.base_sha, gate=self.MARKER_GATE), encoding="utf-8")
        # a finished, reviewed build whose merge is in the branch already, as an older build-task left it (T-66)
        wt = self.worktrees / "t42"
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        sp = Path(git(wt, "rev-parse", "--path-format=absolute", "--git-dir")) / "build-task.json"
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        st = json.loads(sp.read_text())
        (wt / "repaired.md").unlink(); git(wt, "commit", "-qam", "as merged, not repaired")
        st.update({"step": "review", "pr": None, "repair": None, "review_posted": False}); st["shas"]["reviewed_tree"] = "0" * 40
        sp.write_text(json.dumps(st))
        self.agent_log.unlink()
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.roles("builder")), 1, "the red merged tree went to a builder")

    def test_shadow_leaves_origin_tracker_and_gh_untouched(self):
        before_refs = git(self.origin, "show-ref")
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build("T-42", "--project", "demo", "--shadow", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(git(self.origin, "show-ref"), before_refs)
        self.assertEqual(self.read_jsonl(self.tracker_log), [])
        self.assertEqual(self.read_jsonl(self.gh_log), [])
        self.assertEqual(self.read_jsonl(self.pr_watch_log), [])
        self.assertIn("app.py", p.stdout)
        self.assertEqual(self.parse_last_json(p)["status"], "pass")

    def test_limit_keeps_state_and_exits_6(self):
        limit_code = 'status = "limit"\nreset_at = "2026-12-20T18:30:00Z"\nerr = "rate limited"\n'
        agent = self.make_fake_agent_run(limit_code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 6, f"expected exit 6 on limit: {p.stdout} {p.stderr}")
        self.assertIn("2026-12-20T18:30:00Z", p.stdout + p.stderr)
        out = self.parse_last_json(p)
        self.assertEqual(out["rounds"], 0)
        self.assertEqual(out.get("reset_at"), "2026-12-20T18:30:00Z")
        tcalls = self.read_jsonl(self.tracker_log)
        self.assertFalse(any(c and c[0] in ("release", "block") for c in tcalls))
        wt = self.worktrees / "t42"
        gd = Path(git(wt, "rev-parse", "--git-dir"))
        if not gd.is_absolute():
            gd = (wt / gd).resolve()
        self.assertTrue((gd / "build-task.json").is_file())

    def test_missing_runner_binary_exits_6_config_with_no_retry(self):
        # T-271: status config is a config block: no "trying once more", no failed round, state kept
        agent = self.make_fake_agent_run('status = "config"\nerr = "claude binary not found"\n')
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 6, f"{p.stdout} {p.stderr}")
        self.assertNotIn("trying once more", p.stderr)
        out = self.parse_last_json(p)
        self.assertEqual((out["status"], out["rounds"]), ("config", 0))
        self.assertIn("claude binary not found", out["reason"])

    def test_risky_pass_by_opus_goes_to_pr_watch(self):
        # T-290: Opus passed the pushed head, so pr-watch merges it on green instead of waiting for the hourly pr-automerge
        self.doc_path.write_text(make_doc(self.base_sha, risk="risky"), encoding="utf-8")
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        revs = [c["opts"]["model"] for c in self.read_jsonl(self.agent_log) if c["role"] == "reviewer"]
        self.assertTrue(revs and "opus" in revs[-1].lower(), f"a risky review must run on Opus: {revs}")
        self.assertEqual(len(self.read_jsonl(self.pr_watch_log)), 1, "risky + Opus pass must call pr-watch add")

    def test_risky_pass_by_another_reviewer_gets_no_pr_watch(self):
        self.doc_path.write_text(make_doc(self.base_sha, risk="risky"), encoding="utf-8")
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        # the real review-pr, but its verdict line names a non-Opus reviewer
        rv = write_exe(self.bin / "rv-notopus", f"#!/bin/sh\n{REVIEW_PR} \"$@\" | sed 's/\"model\": \"[^\"]*\"/\"model\": \"gemini-helium-high\"/'\nexit 0\n")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent, extra_env={"REVIEW_PR_BIN": str(rv)})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.read_jsonl(self.pr_watch_log), [], "risky task must NOT call pr-watch")
        tcalls = self.read_jsonl(self.tracker_log)
        beat_calls = [c for c in tcalls if c and c[0] == "beat"]
        self.assertTrue(beat_calls, f"risky task must call tracker beat: {tcalls}")
        joined = " ".join(beat_calls[-1])
        self.assertIn("In review", joined)
        self.assertIn("waits for the Opus review", joined)

    def test_a_post_that_gets_no_verdict_yet_keeps_the_build_for_a_later_run(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        rv = write_exe(self.bin / "rv-wait", f"""#!/bin/sh
case " $* " in *" --post "*) echo '{{"verdict": "unusable", "lines": [], "findings": [], "error": "no verdict yet, 1 check(s) still running"}}'; exit 3;; esac
exec {REVIEW_PR} "$@"
""")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent, extra_env={"REVIEW_PR_BIN": str(rv)})
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        self.assertIn("still running", p.stdout + p.stderr)
        self.assertEqual(self.read_jsonl(self.pr_watch_log), [])

    def rv_ci_running(self):
        return write_exe(self.bin / "rv-ci", f"""#!/bin/sh
case " $* " in *" --post "*) echo '{{"verdict": "unusable", "lines": [], "findings": [], "status": "ci_running", "error": "1 check(s) still running"}}'; exit 3;; esac
exec {REVIEW_PR} "$@"
""")

    def test_a_pr_whose_checks_still_run_goes_to_pr_intake_and_ends_the_build(self):
        # T-366: this exited 6 with `error`, so build-dispatch called the build dead and used up its two resumes while CI ran
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           extra_env={"REVIEW_PR_BIN": str(self.rv_ci_running())})
        out = self.parse_last_json(p)
        self.assertEqual((p.returncode, out["status"], out["step"]), (0, "pass", "handover"), p.stdout + p.stderr)
        beat = " ".join([c for c in self.read_jsonl(self.tracker_log) if c and c[0] == "beat"][-1])
        self.assertIn("In review", beat); self.assertIn("pr-intake", beat)
        self.assertEqual(self.read_jsonl(self.pr_watch_log), [], "no merge path before a verdict")

    def test_an_overlay_pr_whose_checks_still_run_waits_because_pr_intake_never_sees_it(self):
        scripts, env = self.overlay_setup()
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=self.OVERLAY_CARD, overlay_clone=scripts), extra_env={**env, "REVIEW_PR_BIN": str(self.rv_ci_running())})
        out = self.parse_last_json(p)
        self.assertEqual((p.returncode, out["status"], out["step"]), (6, "ci_running", "review"), p.stdout + p.stderr)

    def test_handover_moves_the_row_to_in_review_with_the_pr(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.read_jsonl(self.pr_watch_log)), 1)
        beats = [c for c in self.read_jsonl(self.tracker_log) if c and c[0] == "beat"]
        self.assertTrue(beats, "non-risky hand-over must call tracker beat")
        b = beats[-1]
        self.assertEqual(b[b.index("--status") + 1], "In review")
        self.assertEqual(b[b.index("--pr") + 1], "10")
        self.assertEqual(b[b.index("--next") + 1], "handed to pr-watch #10")

    def red_gh(self, rollup):
        """The fake gh, except that `pr view --json state,statusCheckRollup` answers with this rollup."""
        real = self.make_fake_gh()
        return write_exe(self.bin / "gh-red", f"""#!/bin/sh
case " $* " in *statusCheckRollup*) echo '{json.dumps({"state": "OPEN", "statusCheckRollup": rollup})}'; exit 0;; esac
exec {real} "$@"
""")

    def test_a_requeued_row_with_a_red_pr_is_a_fix_round_not_already_handed_over(self):
        # T-402, 2026-12-31: after pr-watch requeued T-243 every dispatch exited "already handed over" and the check stayed red
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        self.assertEqual(self.build42(agent).returncode, 0)
        self.agent_log.unlink(missing_ok=True); self.tracker_log.unlink(missing_ok=True); self.pr_watch_log.unlink(missing_ok=True)
        red = [{"name": "test", "conclusion": "FAILURE", "detailsUrl": "https://example.test/run/1"}]
        fix = self.make_fake_agent_run("(d / 'fix.md').write_text('x\\n')")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=fix, gh=self.red_gh(red),
                           extra_env={"BUILD_TASK_STATE_DIR": str(self.t / "bt-state")})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = self.parse_last_json(p)
        self.assertNotIn("already handed over", out["reason"])
        self.assertEqual(len([c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]), 1, "one builder round on the red PR")
        self.assertTrue(any(c and c[0] == "claim" for c in self.read_jsonl(self.tracker_log)), "the requeued row is claimed again")
        self.assertEqual(len(self.read_jsonl(self.pr_watch_log)), 1, "handed to pr-watch again")
        wt = self.worktrees / "t42"
        self.assertEqual(git(wt, "rev-parse", "HEAD"), git(self.origin, "rev-parse", "refs/heads/feat/t42-add-multiply"), "the fix is pushed")
        self.assertIn("fix.md", git(wt, "diff", "--name-only", "origin/main...HEAD").split())

    def test_a_requeued_row_whose_pr_is_not_red_stays_handed_over(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        self.assertEqual(self.build42(agent).returncode, 0)
        self.agent_log.unlink(missing_ok=True)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent,
                           gh=self.red_gh([{"name": "test", "conclusion": "SUCCESS"}]), extra_env={"BUILD_TASK_STATE_DIR": str(self.t / "bt-state")})
        self.assertEqual((p.returncode, self.parse_last_json(p)["reason"]), (0, "already handed over"), p.stdout + p.stderr)
        self.assertEqual(self.read_jsonl(self.agent_log), [])

    def test_dry_run_and_claim_passthrough(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build("T-42", "--project", "demo", "--dry-run", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.read_jsonl(self.agent_log), [])
        self.assertEqual(self.read_jsonl(self.tracker_log), [])
        self.assertIn("gemini-helium-high", p.stdout)

        for code in (3, 4, 6):
            tr = self.make_fake_tracker(claim_rc=code, claim_msg=f"claim refused {code}")
            p2 = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), tracker=tr, agent=agent)
            self.assertEqual(p2.returncode, code)
            self.assertIn(f"claim refused {code}", p2.stderr + p2.stdout)

    def build42(self, agent, **kw):
        return self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent,
                              extra_env={"BUILD_TASK_STATE_DIR": str(self.t / "bt-state")}, **kw)

    def test_other_peoples_merges_are_not_this_build(self):
        (self.clone / "other.py").write_text("x = 1\n", encoding="utf-8")
        git(self.clone, "add", "other.py"); git(self.clone, "commit", "-qm", "someone else"); git(self.clone, "push", "-q", "origin", "main")
        p = self.build42(self.make_fake_agent_run(self.GOOD_BUILD_CODE))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_stop_without_any_change_is_sent_back_and_every_agent_call_has_a_timeout(self):
        code = "if call_num > 1:\n" + textwrap.indent(self.GOOD_BUILD_CODE, "    ")
        p = self.build42(self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.read_jsonl(self.agent_log)
        self.assertEqual([c["role"] for c in calls], ["builder", "builder", "reviewer"])
        self.assertIn("without changing any file", calls[1]["brief_tail"])
        self.assertTrue(all(float(c["opts"]["timeout"]) > 0 for c in calls))

    def test_the_reviewer_is_told_every_model_that_worked_on_the_branch(self):
        # T-304: Sonnet finishing Gemini's work was reviewed as Sonnet's alone, so Gemini could judge its own code
        code = "if model.startswith('gemini'):\n    (d / 'app.py').write_text('broken(')\nelse:\n" + textwrap.indent(self.GOOD_BUILD_CODE, "    ")
        p = self.build42(self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.read_jsonl(self.agent_log)
        self.assertEqual([c["opts"]["model"] for c in calls if c["role"] == "builder"][-1], "claude-sonnet-5-5-medium")
        self.assertEqual({c["opts"]["model"] for c in calls if c["role"] == "reviewer"}, {"claude-opus-5-5-high"})
        built = [c[c.index("--agent") + 1] for c in self.read_jsonl(self.tracker_log) if c and c[0] == "built"]
        self.assertTrue(built[-1].startswith("agy/") and "sonnet" in built[-1], built)   # agy's Claude model is still agy

    def test_a_retry_without_a_session_gets_the_whole_brief(self):
        agent = self.make_fake_agent_run("if call_num == 1:\n    status = 'timeout'\nelse:\n" + textwrap.indent(self.GOOD_BUILD_CODE, "    "))
        agent.write_text(agent.read_text().replace('f"bld-{model}"', 'None'), encoding="utf-8")
        p = self.build42(agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        b = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(len(b), 2)
        self.assertGreater(b[1]["brief_len"], b[0]["brief_len"])

    def test_a_plain_file_outside_doc_files_is_allowed(self):
        # T-254 outcome mode: Files is where to start, not a fence; only risky paths outside it stop the build
        p = self.build42(self.make_fake_agent_run(self.GOOD_BUILD_CODE + '\n(d / "stray.py").write_text("x = 1\\n")\ntext = "Checked first: grep stray: none"\n'))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len([c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]), 1)

    def test_back_to_the_planner_leaves_a_marker_and_a_new_claim_clears_it(self):
        mk = self.t / "bt-state" / "planner" / "demo.T-42"
        p = self.build42(self.make_fake_agent_run(self.GOOD_BUILD_CODE + '\n(d / "auth_stray.py").write_text("x = 1\\n")\n'))
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertIn("outside_files", mk.read_text())
        self.worktrees_reset()
        p = self.build42(self.make_fake_agent_run(self.GOOD_BUILD_CODE))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(mk.exists())

    def test_a_harness_that_cannot_start_spends_no_rounds(self):
        agent = self.make_fake_agent_run("status = 'error'\nerr = 'agy-guard is not installed'\n")
        agent.write_text(agent.read_text().replace('f"bld-{model}"', 'None'), encoding="utf-8")
        p = self.build42(agent)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        models = [c["opts"]["model"] for c in self.read_jsonl(self.agent_log)]  # T-256: each next model gets one try
        self.assertEqual(len(models), 2 * len(set(models)), f"one retry each, then the next model: {models}")
        self.assertGreater(len(set(models)), 1)

    def test_a_stop_after_a_failed_round_remembers_the_tool_of_the_model_that_worked(self):
        agent = self.make_fake_agent_run("if call_num > 1:\n    status = 'error'\n    err = 'down'\n")
        agent.write_text(agent.read_text().replace('f"bld-{model}"', '(f"bld-{model}" if status == "ok" else None)'), encoding="utf-8")
        p = self.build42(agent)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        st = json.loads(next(self.clone.glob(".git/worktrees/*/build-task.json")).read_text())
        self.assertEqual((st["harness"], st["model"]), ("agy", "gemini-helium-high"))

    def test_reviewer_out_of_quota_keeps_the_build_and_the_next_run_only_reviews(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        good = agent.read_text()
        agent.write_text(good.replace('"status": "ok", "session_id": f"rev-', '"status": "limit", "session_id": f"rev-')
                         .replace('"reset_at": None, "error": None', '"reset_at": "2026-12-20T18:30:00Z", "error": "quota"'), encoding="utf-8")
        p = self.build42(agent)
        out = self.parse_last_json(p)
        self.assertEqual((p.returncode, out["status"], out["step"]), (6, "limit", "review"), p.stdout + p.stderr)
        self.assertIn("2026-12-20T18:30:00Z", out["reason"])
        agent.write_text(good, encoding="utf-8")
        p = self.build42(agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        roles = [c["role"] for c in self.read_jsonl(self.agent_log)]
        self.assertEqual(roles[0], "builder", "one build only")
        self.assertTrue(len(roles) >= 4 and set(roles[1:]) == {"reviewer"}, f"the reviewers were out, then one answered: {roles}")
        self.assertEqual(self.parse_last_json(p)["rounds"], 1)

    def test_gemini_out_the_next_model_carries_on_and_it_is_no_failed_try(self):
        code = "if model.startswith('gemini'):\n    status = 'limit'\nelif call_num == 3:\n    pass\nelse:\n" + textwrap.indent(self.GOOD_BUILD_CODE, "    ")
        p = self.build42(self.make_fake_agent_run(code))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        b = [c["opts"]["model"] for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(b, ["gemini-helium-high", "gemini-4-neon-high", "claude-sonnet-5-5-medium", "claude-sonnet-5-5-medium"], "agy Sonnet leads now, so it gets two tries")
        self.assertEqual(self.parse_last_json(p)["rounds"], 2)

    def test_claude_only_run_asks_no_gemini_and_opus_reviews(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c["role"], c["opts"]["model"], c["opts"].get("pool")) for c in self.read_jsonl(self.agent_log)],
                         [("builder", "sonnet", None), ("reviewer", "opus", "builders")])

    def test_the_only_model_gets_three_tries_and_the_card_says_what_the_reviewer_refused(self):
        rev = {"lines": [{"id": "D1", "status": "not_met", "evidence": "app.py:5"}, *({"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D2", "R1", "C1"))],
               "findings": [{"severity": "blocker", "file": "app.py", "line": 5, "problem": "It is wrong. Files: the stale head\nstill merges " + "x" * 900, "scenario": "x"},
                            {"severity": "minor", "file": "app.py", "line": 1, "problem": "a small thing", "scenario": "x"}]}
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=rev)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertEqual([c["opts"]["model"] for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"], ["sonnet"] * 3)
        note = next(" ".join(c) for c in self.read_jsonl(self.tracker_log) if c and c[0] == "note")
        self.assertIn("the reviewer said - It is wrong. Files the stale head still merges xxx", note)
        self.assertNotIn("Files:", note, "task-doc would read it as the card's own Files line")
        self.assertNotIn("a small thing", note)
        self.assertLess(len(note.split("the reviewer said - ")[1].split(", log ")[0]), 601)

    def seed_failed_reviews(self, n, task="T-42", project="demo"):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
        rows = [{"run": f"old{i}", "start": stamp, "end": stamp, "project": project, "task": task, "step": "review",
                 "harness": "claude", "model": "opus", "round": 1, "verdict": "fail", "result": None} for i in range(n)]
        self.runs_file.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    FAILING_REVIEW = {"lines": [{"id": "D1", "status": "not_met", "evidence": "app.py:5"}, *({"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D2", "R1", "C1"))],
                      "findings": [{"severity": "blocker", "file": "app.py", "line": 5, "problem": "Multiply ignores the sign", "scenario": "x"}]}

    def test_the_fourth_failed_review_on_a_card_across_rebuilds_goes_to_the_planner_with_the_findings(self):
        self.seed_failed_reviews(3)
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=self.FAILING_REVIEW)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        roles = [c["role"] for c in self.read_jsonl(self.agent_log)]
        self.assertEqual(roles.count("reviewer"), 1, roles)  # one more review, not the usual three tries
        self.assertEqual(roles.count("builder"), 1, roles)
        note = next(" ".join(c) for c in self.read_jsonl(self.tracker_log) if c and c[0] == "note")
        self.assertIn("4 failed reviews", note)
        self.assertIn("Multiply ignores the sign", note)

    def test_card_wrong_with_non_minor_finding_sends_back_after_one_review(self):
        reason = "The only Done-when line cannot pass because the API removed that flag."
        rev = {**self.FAILING_REVIEW, "card_wrong": reason}
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=rev)
        p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        roles = [c["role"] for c in self.read_jsonl(self.agent_log)]
        self.assertEqual((roles.count("builder"), roles.count("reviewer")), (1, 1), roles)
        note = next(" ".join(c) for c in self.read_jsonl(self.tracker_log) if c and c[0] == "note")
        self.assertIn("back to the planner: card wrong: " + reason, note)
        self.assertIn("card wrong: " + reason, self.parse_last_json(p)["reason"])

    def test_card_wrong_without_non_minor_finding_does_not_send_back_immediately(self):
        rev = {
            "lines": [{"id": "D1", "status": "not_met", "evidence": "app.py:5"}, *({"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D2", "R1", "C1"))],
            "findings": [{"severity": "minor", "file": "app.py", "line": 1, "problem": "style nit", "scenario": "x"}],
            "card_wrong": "Maybe the card is wrong.",
        }
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=rev)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        roles = [c["role"] for c in self.read_jsonl(self.agent_log)]
        self.assertEqual(roles.count("builder"), 3, "must not send back on minor-only finding")
        note = next(" ".join(c) for c in self.read_jsonl(self.tracker_log) if c and c[0] == "note")
        self.assertNotIn("card wrong:", note)

    def test_card_wrong_on_passing_review_still_passes(self):
        rev = {
            "lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2", "R1", "C1")],
            "findings": [],
            "card_wrong": "Ignore me on a passing review.",
        }
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=rev)
        p = self.build42(agent)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.parse_last_json(p)["status"], "pass")

    def test_only_an_edited_card_starts_the_review_count_over(self):
        self.seed_failed_reviews(3)
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=self.FAILING_REVIEW)
        count = lambda role: [c["role"] for c in self.read_jsonl(self.agent_log)].count(role)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            self.assertEqual(self.build42(agent).returncode, 5)  # the 4th failure: handed back
            builders, reviewers = count("builder"), count("reviewer")
            p = self.build42(agent)  # the same card again (by hand, or any caller but build-dispatch): refused, nothing bought
            self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
            self.assertEqual((count("builder"), count("reviewer")), (builders, reviewers))
            (self.t / "card-edited").write_text("\nNote 2026-12-23: Decided: multiply keeps the sign", encoding="utf-8")  # the planner answers
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertGreater(count("builder"), builders, "an edited card gets a fresh count")
        self.assertGreater(count("reviewer"), reviewers)

    def test_no_review_is_bought_once_the_card_has_four_failed_reviews(self):
        self.seed_failed_reviews(4)
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE, reviewer_json=self.FAILING_REVIEW)
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertEqual([c["role"] for c in self.read_jsonl(self.agent_log) if c["role"] == "reviewer"], [])
        self.assertTrue(any(c and c[0] == "note" and "4 failed reviews" in " ".join(c) for c in self.read_jsonl(self.tracker_log)))

    def test_a_last_try_that_fails_the_gate_shows_no_older_review(self):
        rev = {"lines": [{"id": i, "status": "not_met", "evidence": "app.py:5"} for i in ("D1", "D2", "R1", "C1")],
               "findings": [{"severity": "blocker", "file": "app.py", "line": 5, "problem": "an older fault", "scenario": "x"}]}
        code = self.GOOD_BUILD_CODE + "if call_num == 3:\n    (d / 'app.py').write_text('def add(a, b): return a + b\\ndef multiply(a, b): return 0\\n')\n"
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(self.make_fake_agent_run(code, reviewer_json=rev))
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        note = next(" ".join(c) for c in self.read_jsonl(self.tracker_log) if c and c[0] == "note")
        self.assertIn("all models exhausted after sonnet; last check - gate failed - ", note)

    def test_a_restart_on_the_last_model_never_lets_the_planner_build(self):
        bad = "if call_num == 1 or call_num > 3:\n    status = 'limit' if model.startswith('gemini') else 'ok'\n"
        agent = self.make_fake_agent_run("status = 'ok' if model in ('sonnet', 'opus') else 'limit'\n")
        with mock.patch.dict(os.environ, {"MODEL_FOR_HARNESS": "claude"}):
            p = self.build42(agent)
        self.assertEqual(p.returncode, 5, p.stdout + p.stderr)
        self.assertEqual({c["opts"]["model"] for c in self.read_jsonl(self.agent_log)}, {"sonnet"})

    # --- T-261: the new tests must fail on the base code
    PASS_ON_BASE = textwrap.dedent("""\
        (d / "app.py").write_text("def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return a * b\\n")
        (d / "test_app.py").write_text(
            "import unittest\\nfrom app import add\\n"
            "class AppTest(unittest.TestCase):\\n"
            "    def test_add(self): self.assertEqual(add(1, 2), 3)\\n"
            "    def test_add_again(self): self.assertEqual(add(2, 2), 4)\\n"
            "if __name__ == '__main__': unittest.main()\\n"
        )
    """)

    def test_gemini_out_hands_over_to_claude_outside_the_sandbox_after_one_retry(self):
        sb, real = self.make_fake_sandbox(), self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        log = self.t / "starts.log"
        agent = write_exe(self.bin / "agy-down", f"""#!/bin/sh
case "$*" in *"--role builder"*"--harness agy"*) echo agy >>{log}; echo '{{"status": "error", "session_id": null, "error": "agy broke"}}'; exit 1;; esac
exec {real} "$@"
""")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), "--user", "agy-1",
                           agent=agent, extra_env={"SANDBOX_RUN_BIN": str(sb), "BUILD_TASK_RETRY_WAIT": "0"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("agy broke", p.stderr)
        built = [c["opts"]["harness"] for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(built, ["claude"])
        starts = log.read_text().split()
        self.assertEqual(len(starts), 6, "each agy model is tried twice")

    def test_tests_that_pass_on_base_are_sent_back_and_the_base_run_uses_the_sandbox(self):
        code = "if call_num == 1:\n" + textwrap.indent(self.PASS_ON_BASE, "    ") + "else:\n" + textwrap.indent(self.GOOD_BUILD_CODE, "    ")
        agent = self.make_fake_agent_run(code)
        sb = self.make_fake_sandbox()
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), "--user", "agy-1", agent=agent, extra_env={"SANDBOX_RUN_BIN": str(sb)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.parse_last_json(p)["rounds"], 2)
        acalls = [c for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"]
        self.assertEqual(len(acalls), 2)
        self.assertIn("tests_pass_on_base", acalls[1]["brief_tail"])
        self.assertEqual(len([c for c in self.read_jsonl(self.agent_log) if c["role"] == "reviewer"]), 1, "no review of work that proves nothing")
        dirs = [json.loads(l)[json.loads(l).index("--dir") + 1] for l in (self.bin / "sandbox.jsonl").read_text().splitlines()]
        self.assertTrue(any("base-proof" in d for d in dirs), f"the base gate must run as the same sandbox user: {dirs}")
        self.assertTrue(all(json.loads(l)[json.loads(l).index("--user") + 1] == "agy-1" for l in (self.bin / "sandbox.jsonl").read_text().splitlines()))
        self.assertEqual([x for x in (self.t / "worktrees").iterdir() if "base-proof" in x.name], [], "the temporary worktree is removed")

    def test_code_without_a_test_change_is_refused_unless_the_doc_says_none(self):
        code = textwrap.dedent("""\
            (d / "app.py").write_text("def add(a, b):\\n    return a + b\\n\\ndef multiply(a, b):\\n    return a * b\\n")
        """)
        agent = self.make_fake_agent_run(code)
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path), agent=agent)
        self.assertNotEqual(p.returncode, 0, "code with no test change never ships")
        self.assertIn("no_tests", "".join(c["brief_tail"] for c in self.read_jsonl(self.agent_log) if c["role"] == "builder"))
        self.assertEqual([c for c in self.read_jsonl(self.agent_log) if c["role"] == "reviewer"], [])

    def test_tests_none_with_a_reason_lets_code_without_tests_through(self):
        mod = self.load_build_task()
        doc = {"sections": {"Tests": "- Failing first: none: a one-line config change with no behaviour to test.\n- Gate: `python3 test_app.py`"}}
        ns = "M\tapp.py\n"
        self.assertIsNone(mod.base_proof(self.clone, self.base_sha, ns, ["python3 test_app.py"], doc, self.t, 1))
        doc = {"sections": {"Tests": "- Failing first: `test_x` fails.\n- Gate: `python3 test_app.py`"}}
        self.assertIn("no_tests", mod.base_proof(self.clone, self.base_sha, ns, ["python3 test_app.py"], doc, self.t, 1))

    BRIEF = ("Objective: one multiply helper. Output format: one draft PR. Tools and sources: the repo. "
             "Boundaries: nothing else changes. Evidence: the test red then green. ")
    CARD = (BRIEF + "Problem: 3 callers multiply by hand and mail bob@corp.example about it. Files: app.py. "
            "Done when: (1) multiply(3, 4) returns 12 (2) a string is refused with TypeError. Test loop: python3 test_app.py with a new test.")

    def card_env(self, gate="GATE='python3 test_app.py'\n"):
        conf = self.t / "conf"; conf.mkdir(exist_ok=True)
        (conf / "demo.conf").write_text(gate)
        return {"PR_INTAKE_CONF_DIR": str(conf), "BUILD_TASK_STATE_DIR": str(self.t / "bts")}

    def test_a_bundled_pair_is_one_pr_that_closes_both_cards(self):
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2", "D3")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=self.CARD + "\nBundle: T-43", member=self.BRIEF + "Done when: (1) multiply(0, 4) returns 0"),
                           extra_env=self.card_env())
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        body = json.loads(self.pr_state_file.read_text())["prs"][0]["body"]
        self.assertTrue(body.startswith("Closes T-42\nCloses T-43\n"), body[:80])

    def test_agy_and_claude_builders_get_the_same_brief(self):
        briefs = []
        for harness, model in (("agy", "gemini-test"), ("claude", "sonnet")):
            self.setUp()
            build = json.dumps({"harness": harness, "model": model, "effort": "low"})
            review = json.dumps({"harness": "claude", "model": "opus", "effort": "low"})   # never the model that built it
            route = write_exe(self.bin / "route", "#!/bin/sh\ncase \"$*\" in *'--step review'*) echo '" + review + "';; *) echo '" + build + "';; esac\n")
            p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}),
                               tracker=self.make_fake_tracker(doc_col="", card=self.CARD), model_for=route, extra_env=self.card_env())
            self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
            brief = (Path(git(self.worktrees / "t42", "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text()
            briefs.append(re.sub(r"base: \w+", "base: X", brief))
        self.assertEqual(briefs[0], briefs[1])
        self.assertIn("## Boundaries", briefs[0])

    def test_a_row_without_a_doc_is_built_from_its_card(self):
        (self.clone / "AGENTS.md").write_text("# rules\nsecret-sauce line\n"); git(self.clone, "add", "AGENTS.md")
        git(self.clone, "commit", "-qm", "rules"); git(self.clone, "push", "-q", "origin", "HEAD:main")
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=self.CARD), extra_env=self.card_env())
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        brief = (Path(git(self.worktrees / "t42", "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text()
        self.assertIn("1. multiply(3, 4) returns 12", brief)
        self.assertIn("- Gate: `python3 test_app.py`", brief)
        self.assertIn("`AGENTS.md`", brief)
        self.assertNotIn("secret-sauce", brief, "the repo's rules are read in place, not copied")
        self.assertNotIn("bob@corp.example", brief)
        body = json.loads(self.pr_state_file.read_text())["prs"][0]["body"]
        self.assertIn("- tracker card T-42", body)
        self.assertNotIn("task-doc check", body)

    def test_a_killed_card_build_resumes_from_the_card_not_its_left_over_temp_file(self):
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        down = "status = 'limit'\n"
        run = lambda code: self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(code, rev),
                                          tracker=self.make_fake_tracker(doc_col="", card=self.CARD), extra_env=self.card_env())
        p = run(down)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        saved = Path(json.loads(next(self.clone.glob(".git/worktrees/*/build-task.json")).read_text())["doc_path"])
        if saved.is_absolute():   # a killed build never cleans its temp dir
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_text("# T-42: x\n\n## Done when\n1. multiply(3, 4) returns 12\n")
            self.addCleanup(shutil.rmtree, saved.parent, True)
        self.agent_log.unlink()
        p = run(self.GOOD_BUILD_CODE)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_a_build_already_running_is_not_sent_back_for_a_missing_brief_part(self):
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        run = lambda code, card: self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(code, rev),
                                                tracker=self.make_fake_tracker(doc_col="", card=card), extra_env=self.card_env())
        p = run("status = 'limit'\n", self.CARD)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        p = run(self.GOOD_BUILD_CODE, self.CARD.replace("Boundaries: nothing else changes. ", ""))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_a_card_with_no_done_when_waits_for_its_planner_without_a_claim(self):
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card="Problem: x is slow"), extra_env=self.card_env())
        self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), p.stderr)
        self.assertTrue((self.t / "bts" / "planner" / "demo.T-42").exists())
        self.assertNotIn("claim", [c[0] for c in self.read_jsonl(self.tracker_log)])

    def test_a_card_that_lacks_part_of_the_brief_goes_back_to_its_planner(self):
        full = dict(card=self.CARD)
        for name, kw, missing in (
                ("lead", dict(card=self.CARD.replace("Boundaries: nothing else changes. ", "")), "T-42: the card does not state Boundaries"),
                ("member", dict(full, card=self.CARD + "\nBundle: T-43", member="Done when: (1) multiply(0, 4) returns 0"), "T-43: the card does not state Objective"),
                ("member without Done when", dict(full, card=self.CARD + "\nBundle: T-43", member=self.BRIEF), "T-43 is bundled into T-42")):
            with self.subTest(name):
                p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                                   tracker=self.make_fake_tracker(doc_col="", **kw), extra_env=self.card_env())
                self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), p.stdout + p.stderr)
                self.assertIn(missing, self.parse_last_json(p)["reason"])
                self.assertEqual("tracker note T-42 \"T-43 now" in self.parse_last_json(p)["reason"], name.startswith("member"))
                self.assertNotIn("claim", [c[0] for c in self.read_jsonl(self.tracker_log)])
                self.assertFalse(self.agent_log.exists())

    def test_a_card_with_no_file_and_only_a_wait_goes_back_to_its_planner(self):
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card=self.BRIEF + "Problem: repeats. Done when: the class does not appear for 7 days."), extra_env=self.card_env())
        self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), p.stderr)
        self.assertIn("no buildable outcome", self.parse_last_json(p)["reason"])
        self.assertNotIn("claim", [c[0] for c in self.read_jsonl(self.tracker_log)])

    def test_a_lane_without_a_gate_fails_and_blames_the_lane_not_the_card(self):
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card=self.CARD), extra_env=self.card_env("REPO=x\n"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("no usable GATE=", self.parse_last_json(p)["reason"])
        self.assertFalse((self.t / "bts" / "planner" / "demo.T-42").exists())

    OVERLAY_CARD = (BRIEF + "Problem: bh-ci lives in the scripts repo.\nRepo: acme/scripts\nGate: `python3 test_app.py`\nFiles: app.py\n"
                    "Done when: (1) multiply(3, 4) returns 12 (2) a string is refused with TypeError.\n"
                    "Test loop: a new test; gate: python3 -V; the PR shows it red on main.")

    def overlay_setup(self):
        scripts = self.t / "clones" / "scripts"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(scripts)], check=True)
        git(scripts, "config", "user.email", "tester@example.invalid"); git(scripts, "config", "user.name", "tester")
        (self.clone / "demo_only.txt").write_text("x\n"); git(self.clone, "add", "demo_only.txt")
        git(self.clone, "commit", "-qm", "demo only"); git(self.clone, "push", "-q", "origin", "main")
        env = self.card_env("GATE='python3 -V'\nGUARD_REPOS=('acme/scripts|bases=main|branch=^feat/t(\\d+)-')\n")
        env["TASK_DOC_CLONES"] = str(self.t / "clones")
        return scripts, env

    def test_a_card_with_a_repo_line_is_built_and_opened_in_that_repo(self):
        scripts, env = self.overlay_setup()
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=self.OVERLAY_CARD, overlay_clone=scripts), extra_env=env)
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        claim = next(c for c in self.read_jsonl(self.tracker_log) if c[0] == "claim")
        self.assertEqual((claim[claim.index("--repo") + 1], claim[claim.index("--base") + 1]), ("acme/scripts", "main"))
        wt = self.worktrees / "t42"
        self.assertEqual(Path(git(wt, "rev-parse", "--git-common-dir")).resolve(), (scripts / ".git").resolve())
        self.assertEqual(git(wt, "rev-parse", "--abbrev-ref", "HEAD"), "feat/t42-add-multiply")
        create = next(c for c in self.read_jsonl(self.gh_log) if c[:2] == ["pr", "create"])
        self.assertEqual((create[create.index("-R") + 1], create[create.index("--base") + 1]), ("acme/scripts", "main"))
        self.assertEqual(next(c for c in self.read_jsonl(self.pr_watch_log))[:4], ["add", "10", "-R", "acme/scripts"])
        brief = (Path(git(wt, "rev-parse", "--absolute-git-dir")) / "build-brief.md").read_text()
        self.assertIn("- Gate: `python3 test_app.py`", brief)

    def test_a_card_whose_files_are_in_two_repos_is_refused_before_any_model_runs(self):
        scripts, env = self.overlay_setup()
        card = self.OVERLAY_CARD.replace("Files: app.py", "Files: app.py, demo_only.txt")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card=card, overlay_clone=scripts), extra_env=env)
        self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), p.stderr)
        self.assertIn("card spans two repos: split it", self.parse_last_json(p)["reason"])
        self.assertNotIn("claim", [c[0] for c in self.read_jsonl(self.tracker_log)])
        self.assertFalse(self.agent_log.exists())

    def test_a_card_naming_files_outside_the_repo_is_handed_back_before_any_model_runs(self):
        card = self.OVERLAY_CARD.replace("Repo: acme/scripts\n", "").replace("Files: app.py", "Files: app.py, /etc/claude-routines/demo.conf")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card=card), extra_env=self.card_env("GATE='python3 -V'\n"))
        self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), p.stderr)
        self.assertIn("card names files outside", self.parse_last_json(p)["reason"])
        self.assertFalse(self.agent_log.exists())

    def test_t268_overlay_card_with_dated_repo_note_ignores_stale_project_repo_state(self):
        """T-268: a card whose `Repo 2026-12-30:` note targets an overlay repo must build in that overlay repo even if an
        earlier misdispatched run left a build-task.json worktree in the project's own repo."""
        scripts, env = self.overlay_setup()
        stale_wt = self.worktrees / "t42-stale"
        git(self.clone, "worktree", "add", "-q", "-b", "feat/t42-stale", str(stale_wt), "HEAD")
        stale_gd = Path(git(stale_wt, "rev-parse", "--absolute-git-dir"))
        (stale_gd / "build-task.json").write_text(json.dumps({
            "task": "T-42", "project": "demo", "step": "build", "round": 1, "repo": "acme/demo",
            "overlay": False, "worktree": str(stale_wt), "branch": "feat/t42-stale", "shas": {"base": self.base_sha},
        }), encoding="utf-8")
        card = self.OVERLAY_CARD.replace("Repo: acme/scripts\n", "") + "\nRepo 2026-12-30: acme/scripts\n"
        rev = {"lines": [{"id": i, "status": "met", "evidence": "app.py:5"} for i in ("D1", "D2")], "findings": []}
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE, rev),
                           tracker=self.make_fake_tracker(doc_col="", card=card, overlay_clone=scripts), extra_env=env)
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\nstderr={p.stderr}")
        claim = next(c for c in self.read_jsonl(self.tracker_log) if c[0] == "claim")
        self.assertEqual((claim[claim.index("--repo") + 1], claim[claim.index("--base") + 1]), ("acme/scripts", "main"))
        create = next(c for c in self.read_jsonl(self.gh_log) if c[:2] == ["pr", "create"])
        self.assertEqual(create[create.index("-R") + 1], "acme/scripts")

    def test_t268_unguarded_repo_card_is_handed_back_to_planner(self):
        scripts, env = self.overlay_setup()
        card = self.OVERLAY_CARD.replace("Repo: acme/scripts\n", "Repo: acme/unguarded\n")
        p = self.run_build("T-42", "--project", "demo", "--repo-dir", str(self.clone), agent=self.make_fake_agent_run(self.GOOD_BUILD_CODE),
                           tracker=self.make_fake_tracker(doc_col="", card=card, overlay_clone=scripts), extra_env=env)
        self.assertEqual((p.returncode, self.parse_last_json(p)["status"]), (5, "planner"), f"stdout={p.stdout}\nstderr={p.stderr}")
        self.assertIn("not in the lane's GUARD_REPOS", self.parse_last_json(p)["reason"])
        self.assertFalse(self.agent_log.exists())

    def load_build_task(self):
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader
        loader = SourceFileLoader("build_task_mod", str(BUILD_TASK))   # load_module() is gone in Python 3.15
        mod = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        return mod

    def test_the_review_snapshot_keeps_tracked_files_that_gitignore_matches(self):
        r = self.clone
        for name in ("kept.min.js", "gone.min.js"):
            (r / "vendor").mkdir(exist_ok=True); (r / "vendor" / name).write_text("x\n")
        (r / ".gitignore").write_text("vendor/\n")
        git(r, "add", "-f", "."); git(r, "commit", "-q", "-m", "vendored"); (r / "vendor" / "gone.min.js").unlink()
        (r / "vendor" / "junk.js").write_text("built\n"); (r / "new.py").write_text("y = 1\n")
        env, _, _ = self.load_build_task().temp_snapshot(r)
        self.addCleanup(Path(env["GIT_INDEX_FILE"]).unlink, True)
        out = subprocess.run(["git", "-C", str(r), "diff", "--cached", "--name-status", "HEAD"], env=env, capture_output=True, text=True).stdout
        self.assertEqual(out.split("\n")[:-1], ["A\tnew.py", "D\tvendor/gone.min.js"])

    def test_docs_only_and_tests_only_diffs_skip_the_base_run(self):
        mod = self.load_build_task()
        doc = {"sections": {"Tests": ""}}
        for ns in ("M\tREADME.md\n", "A\tdocs/x.txt\nM\tdocs/y.json\n", "M\ttest_app.py\n", "M\tpackage-lock.json\n"):
            with self.subTest(ns=ns):
                self.assertIsNone(mod.base_proof(self.clone, self.base_sha, ns, ["python3 test_app.py"], doc, self.t, 1))

    def test_a_base_run_that_cannot_be_set_up_is_no_proof_and_no_refusal(self):
        mod = self.load_build_task()
        doc = {"sections": {"Tests": ""}}
        (self.clone / "test_app.py").write_text((self.clone / "test_app.py").read_text() + "# touched\n")
        self.assertIsNone(mod.base_proof(self.clone, "0" * 40, "M\tapp.py\nM\ttest_app.py\n", ["python3 test_app.py"], doc, self.t, 1))
        git(self.clone, "checkout", "-q", "test_app.py")

    def saved_edits(self, files: dict, *, task="T-42", stamp="20261226T000000Z") -> str:
        """A refs/wip commit as tracker saves it: `files` (None deletes) on top of the current origin/main."""
        wt = self.t / f"wip-{stamp}-{task}"
        git(self.clone, "worktree", "add", "-q", "--detach", str(wt), "origin/main")
        for name, text in files.items():
            (wt / name).unlink() if text is None else (wt / name).write_text(text, encoding="utf-8")
        git(wt, "add", "-A"); git(wt, "commit", "-qm", "wip")
        ref = f"refs/wip/{task}/{stamp}"
        git(self.clone, "update-ref", ref, git(wt, "rev-parse", "HEAD"))
        git(self.clone, "worktree", "remove", "--force", str(wt))
        return ref

    def marker(self, reason: str, ref: str, builders="sonnet") -> Path:
        mk = self.t / "bt-state" / "planner" / "demo.T-42"
        mk.parent.mkdir(parents=True, exist_ok=True)
        mk.write_text(f"back to the planner: {reason}, log /x/gate.log, wip {ref}\n" + (f"builders: {builders}\n" if builders else ""), encoding="utf-8")
        return mk

    def restore_into(self, note_reason: str, ref: str, wt: Path, has_reviewer=lambda b: True, builders="sonnet"):
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader
        loader = SourceFileLoader("wip_restore_mod", str(REPO / "lib" / "wip_restore.py"))
        mod = module_from_spec(spec_from_loader(loader.name, loader)); loader.exec_module(mod)
        return mod.restore(wt, "main", "T-42", self.marker(note_reason, ref, builders), self.load_build_task().temp_snapshot, has_reviewer)

    def fresh_worktree(self, name="claimed") -> Path:
        wt = self.worktrees / name
        git(self.clone, "worktree", "add", "-q", "-b", f"feat/{name}", str(wt), "origin/main")
        git(wt, "commit", "-q", "--allow-empty", "-m", "chore(claim): reserve")
        return wt

    def assert_untouched(self, wt: Path):
        self.assertEqual(git(wt, "status", "--porcelain"), "")
        self.assertNotIn("<<<<<<<", (wt / "app.py").read_text())
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD"):
            self.assertFalse((Path(git(wt, "rev-parse", "--absolute-git-dir")) / name).exists())

    def test_saved_edits_come_back_uncommitted_with_new_and_deleted_files_and_only_once(self):
        ref = self.saved_edits({"app.py": "def add(a, b):\n    return a + b\n\nHALF = 1\n", "new.py": "NEW = 1\n", "AGENTS.md": None})
        wt = self.fresh_worktree()
        head = git(wt, "rev-parse", "HEAD")
        for _ in range(2):   # a crash between the restore and the saved state runs it again
            got = self.restore_into("all models exhausted after sonnet", ref, wt)
            self.assertIn("HALF", (wt / "app.py").read_text())
            self.assertEqual((wt / "new.py").read_text(), "NEW = 1\n")
            self.assertFalse((wt / "AGENTS.md").exists())
            self.assertEqual(git(wt, "rev-parse", "HEAD"), head)
            self.assertEqual(git(wt, "diff", "--cached", "--name-only"), "")
            self.assertIn("all models exhausted", got["brief"])
        self.assertEqual((wt / "app.py").read_text().count("HALF"), 1)

    def test_a_branch_that_already_has_some_of_the_edits_still_restores_the_rest(self):
        ref = self.saved_edits({"new.py": "NEW = 1\n", "other.py": "B = 2\n"})
        wt = self.fresh_worktree()
        (wt / "new.py").write_text("NEW = 1\n"); git(wt, "add", "-A"); git(wt, "commit", "-qm", "half of it")
        self.assertIsNotNone(self.restore_into("4 failed reviews on this card, no more reviews until its text changes", ref, wt))
        self.assertEqual(git(wt, "status", "--porcelain"), "?? other.py")

    def test_edits_that_are_the_problem_an_unknown_reason_or_another_cards_ref_start_clean(self):
        ref = self.saved_edits({"new.py": "NEW = 1\n"})
        other = self.saved_edits({"new.py": "NEW = 2\n"}, task="T-41", stamp="20261226T000001Z")
        wt = self.fresh_worktree()
        repair = "review failed after merging origin/main, and the repair round did not hold; last - x"
        for why, r in (("diff_too_large: 900 changed", ref), ("outside_files: x", ref), ("secret: x", ref), ("card wrong: x", ref),
                       ("cannot be reviewed: x", ref), ("weakened_test: x", ref), ("deleted_test: x", ref), ("something new", ref),
                       ("card wrong: " + repair, ref), ("all models exhausted after sonnet", other),
                       ("all models exhausted after sonnet", "refs/wip/T-42/gone")):
            with self.subTest(why=why, ref=r):
                self.assertIsNone(self.restore_into(why, r, wt))
                self.assert_untouched(wt)
        # edits whose builders are unknown could end up judged by the model that wrote them
        self.assertIsNone(self.restore_into("all models exhausted after sonnet", ref, wt, builders=None))
        self.assert_untouched(wt)
        self.assertIsNotNone(self.restore_into(repair, ref, wt))

    def test_saved_edits_that_conflict_or_leave_no_reviewer_start_clean(self):
        ref = self.saved_edits({"app.py": "OLD = 1\n", "new.py": "NEW = 1\n"})
        (self.clone / "app.py").write_text("OTHER = 2\n")
        git(self.clone, "add", "app.py"); git(self.clone, "commit", "-qm", "base moved"); git(self.clone, "push", "-q", "origin", "main")
        wt = self.fresh_worktree()
        self.assertIsNone(self.restore_into("all models exhausted after sonnet", ref, wt))
        self.assert_untouched(wt); self.assertFalse((wt / "new.py").exists())
        ref2 = self.saved_edits({"new.py": "NEW = 1\n"}, stamp="20261226T000002Z")
        self.assertIsNone(self.restore_into("all models exhausted after sonnet", ref2, wt, has_reviewer=lambda b: False))
        self.assert_untouched(wt)

    def test_the_next_build_starts_from_the_edits_of_the_one_sent_back(self):
        """T-337: rebuilds started from an empty tree although the earlier edits were saved."""
        env = {"BUILD_TASK_STATE_DIR": str(self.t / "bt-state")}
        half = "(d / 'half.py').write_text('HALF = 1\\n')\n" + "(d / 'app.py').write_text('def add(a, b):\\n    return a + b\\n\\nHALF = 1\\n')\n"
        args = ("T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path))
        doc = make_doc(self.base_sha, files=["app.py", "test_app.py", "half.py"])
        self.doc_path.write_text(doc.replace("`half.py`", "`half.py` (new)"), encoding="utf-8")
        p1 = self.run_build(*args, agent=self.make_fake_agent_run(half), extra_env=env)
        self.assertEqual(p1.returncode, 5, p1.stdout + p1.stderr)
        mk = (self.t / "bt-state" / "planner" / "demo.T-42").read_text()
        self.assertIn("builders: ", mk)
        seen = self.t / "seen.txt"
        look = (f"s = Path({str(seen)!r})\n"   # the first call only: a later round gets its feedback, not the brief
                f"s.exists() or s.write_text(str((d / 'half.py').is_file()) + ' ' + str('## Earlier edits' in brief))\n")
        self.agent_log.unlink()
        p2 = self.run_build(*args, agent=self.make_fake_agent_run(look + self.GOOD_BUILD_CODE), extra_env=env)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(seen.read_text(), "True True")
        self.assertIn("restored edits from refs/wip/T-42/", p2.stderr)
        self.assertIn("half.py", git(self.origin, "ls-tree", "--name-only", "feat/t42-add-multiply"))
        built = [c for c in self.read_jsonl(self.tracker_log) if c[0] == "built"]
        self.assertGreater(len(built), 1, "the earlier builders are still named as builders of this work")

    def test_script_and_rules_line_limits(self):
        self.assertLessEqual(len(BUILDER_RULES.read_text(encoding="utf-8").splitlines()), 25)
        self.assertLess(len(REVIEW_PR.read_text(encoding="utf-8").splitlines()), 930)  # T-368: the repo decides the tools (4); T-366: carry a pass over a base merge, no verdict while CI runs (about 28); T-259: one-command mode, sandbox user, probe; T-306: ledger row per model call, the card's cap (about 75); T-310: verdict reuse (about 45); T-324: card_wrong and failed-review why (about 20)
        self.assertLess(len(BUILD_TASK.read_text(encoding="utf-8").splitlines()), 845)  # T-402 the fix round for a requeued red PR (about 16); T-243 the oai key variable through sandbox-run (2); T-337 restore of saved edits and the no-verdict stop (about 17); T-345 the base-merge conflict round (about 16); T-333 the repair round after a base merge (about 25); T-296 overlay repo, T-261 added the base proof (about 50 lines), `Checked first:` about 20, T-306 the review cap, T-322 catch-up to base and the source-only size limit (about 28), T-316 the brief check for new builds only (about 10), T-318 the hand-back saves the worktree (about 20)

    def make_rate_limit_gh(self, *, fail_times=1, reset_offset=2) -> Path:
        cnt_file = self.t / "pr_create_attempts.txt"
        cnt_file.write_text("0", encoding="utf-8")
        ts_file = self.t / "pr_create_times.jsonl"
        return write_exe(
            self.bin / "fake-gh-rl",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, subprocess, sys, time
                from pathlib import Path
                args = sys.argv[1:]
                with open({str(self.gh_log)!r}, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(args) + "\\n")
                st_p = Path({str(self.pr_state_file)!r})
                st = json.loads(st_p.read_text(encoding="utf-8"))
                if len(args) >= 2 and args[0] == "api" and args[1] == "rate_limit":
                    reset_at = int(time.time()) + {reset_offset}
                    print(json.dumps({{"resources": {{"graphql": {{"remaining": 0, "reset": reset_at}}}}}}))
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "list":
                    print("[]")
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "create":
                    cp = Path({str(cnt_file)!r})
                    n = int(cp.read_text()) + 1
                    cp.write_text(str(n))
                    with open({str(ts_file)!r}, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(time.time()) + "\\n")
                    if n <= {fail_times}:
                        print("GraphQL: API rate limit already exceeded for user ID 168410412.", file=sys.stderr)
                        sys.exit(1)
                    num = len(st["prs"]) + 10
                    head = args[args.index("--head") + 1]
                    body = args[args.index("--body") + 1]
                    title = args[args.index("--title") + 1]
                    sha = subprocess.check_output(["git", "-C", {str(self.origin)!r}, "rev-parse", f"refs/heads/{{head}}"], text=True).strip()
                    st["prs"].append({{"number": num, "head": head, "headRefOid": sha, "body": body, "title": title}})
                    st_p.write_text(json.dumps(st), encoding="utf-8")
                    print(f"https://github.com/acme/demo/pull/{{num}}")
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "pr" and args[1] == "view":
                    num = int(args[2])
                    pr = next((p for p in st["prs"] if p["number"] == num), None)
                    head_sha = subprocess.check_output(["git", "-C", {str(self.origin)!r}, "rev-parse", f"refs/heads/{{pr['head']}}"], text=True).strip() if pr else ""
                    print(json.dumps({{"headRefOid": head_sha}}))
                    sys.exit(0)
                if len(args) >= 2 and args[0] == "api" and "/contents/" in args[-1]:
                    print(Path({str(self.doc_path)!r}).read_text(encoding="utf-8"))
                    sys.exit(0)
                print(json.dumps({{"ok": True}}))
                sys.exit(0)
            """),
        )

    def test_pr_create_rate_limit_waits_and_retries_once(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        gh = self.make_rate_limit_gh(fail_times=1, reset_offset=2)
        p = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=gh, extra_env={"BUILD_TASK_RATE_LIMIT_PAD": "0"},
        )
        self.assertEqual(p.returncode, 0, f"stdout={p.stdout}\\nstderr={p.stderr}")
        res = self.parse_last_json(p)
        self.assertEqual((res["status"], res["pr"]), ("pass", 10))
        gh_calls = self.read_jsonl(self.gh_log)
        self.assertIn(["api", "rate_limit"], gh_calls)
        creates = [c for c in gh_calls if c[:2] == ["pr", "create"]]
        self.assertEqual(len(creates), 2, gh_calls)
        times = self.read_jsonl(self.t / "pr_create_times.jsonl")
        self.assertEqual(len(times), 2)
        self.assertGreaterEqual(times[1] - times[0], 0.5, f"expected wait before retry: {times}")
        self.assertIn("rate limit", p.stderr.lower())

    def test_pr_create_persistent_rate_limit_exits_limit_not_died(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        gh = self.make_rate_limit_gh(fail_times=5, reset_offset=0)
        p = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=gh, extra_env={"BUILD_TASK_RATE_LIMIT_PAD": "0"},
        )
        self.assertEqual(p.returncode, 6, f"expected exit 6 (limit), got {p.returncode}: {p.stdout}\\n{p.stderr}")
        res = self.parse_last_json(p)
        self.assertEqual((res["status"], res["step"]), ("limit", "pr"))
        self.assertIn("reset_at=", res["reason"])
        creates = [c for c in self.read_jsonl(self.gh_log) if c[:2] == ["pr", "create"]]
        self.assertEqual(len(creates), 2, creates)

    def test_pr_create_non_rate_limit_error_does_not_retry(self):
        agent = self.make_fake_agent_run(self.GOOD_BUILD_CODE)
        p = self.run_build(
            "T-42", "--project", "demo", "--repo-dir", str(self.clone), "--doc", str(self.doc_path),
            agent=agent, gh=self.make_fake_gh(fail_pr_create=True),
        )
        self.assertEqual(p.returncode, 1)
        gh_calls = self.read_jsonl(self.gh_log)
        self.assertNotIn(["api", "rate_limit"], gh_calls)
        self.assertEqual(len([c for c in gh_calls if c[:2] == ["pr", "create"]]), 1)


if __name__ == "__main__":
    unittest.main()
