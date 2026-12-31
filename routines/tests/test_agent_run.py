#!/usr/bin/env python3
"""Tests for routines/bin/agent-run and lib/adapters/*. Uses fake agy/claude on PATH only. No network, no real models.
Usage: python3 routines/tests/test_agent_run.py"""
import http.server
import json
import os
import threading
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
AGENT_RUN = REPO / "routines" / "bin" / "agent-run"
ADAPTERS_DIR = REPO / "lib" / "adapters"
AGY_SETTINGS = ADAPTERS_DIR / "agy-settings.json"


def init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "tester"], check=True)
    (path / "file.txt").write_text("initial\n")
    subprocess.run(["git", "-C", str(path), "add", "file.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


def write_exe(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class AgentRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        self.bin = self.t / "bin"
        self.bin.mkdir()
        self.repo = init_git_repo(self.t / "repo")
        self.brief = self.t / "brief.md"
        self.brief.write_text("Implement the requested change.\n")
        self.state = self.t / "state"
        self.state.mkdir()
        self.guarded = True

    def base_env(self, extra=None):
        e = {
            "PATH": f"{self.bin}:{os.environ.get('PATH', '')}",
            "HOME": str(self.t / "home"),
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "TMPDIR": str(self.t),
            "USER": "tester",
            "SHELL": "/bin/sh",
            "XDG_STATE_HOME": str(self.state),
            "AGENT_ACCOUNTS_ENV": str(self.t / "no-routines.env"),  # never the accounts of the machine it runs on
        }
        hooks = self.t / "home" / ".gemini" / "config"
        hooks.mkdir(parents=True, exist_ok=True)
        if self.guarded:
            (hooks / "hooks.json").write_text('{"agy-guard": {"PreToolUse": []}}')
        if extra:
            e.update(extra)
        return e

    def run_agent(self, *args, env=None, script=None):
        cmd = ["python3", str(script or AGENT_RUN), *args]
        return subprocess.run(cmd, env=self.base_env(env), capture_output=True, text=True)

    def parse_one_json(self, p):
        lines = [l for l in p.stdout.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, f"expected one JSON object on stdout, got stdout={p.stdout!r} stderr={p.stderr!r}")
        data = json.loads(lines[0])
        for key in ("status", "session_id", "model", "tokens", "seconds", "text", "reset_at", "error"):
            self.assertIn(key, data)
        for tk in ("in", "out", "cached"):
            self.assertIn(tk, data["tokens"])
        return data

    def make_fake_agy(self, script_body: str, version: str = "1.6.1"):
        code = textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, os, sys
            args = sys.argv[1:]
            if args == ["--version"]:
                print("agy {version}")
                sys.exit(0)
        """) + textwrap.dedent(script_body)
        return write_exe(self.bin / "agy", code)

    def make_fake_claude(self, script_body: str):
        code = "#!/usr/bin/env python3\nimport json, os, sys\nargs = sys.argv[1:]\n" + textwrap.dedent(script_body)
        return write_exe(self.bin / "claude", code)

    def test_usage_errors_exit_2(self):
        cases = [
            (),
            ("--role", "admin", "--harness", "agy", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief)),
            ("--role", "builder", "--harness", "codex", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief)),
            ("--role", "builder", "--harness", "agy", "--model", "m", "--dir", str(self.t / "nope"), "--brief", str(self.brief)),
            ("--role", "builder", "--harness", "agy", "--model", "m", "--dir", str(self.repo), "--brief", str(self.t / "nope")),
            ("--role", "builder", "--harness", "agy", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief), "--timeout", "0"),
            ("--selftest", "claude"),
        ]
        for args in cases:
            with self.subTest(args=args):
                p = self.run_agent(*args)
                self.assertEqual(p.returncode, 2, f"stdout={p.stdout!r} stderr={p.stderr!r}")

    def test_agy_ok_and_flags_and_resume(self):
        log = self.t / "agy_calls.jsonl"
        self.make_fake_agy(f"""
            settings_path = args[args.index("--settings") + 1]
            settings_data = json.loads(open(settings_path).read())
            with open({str(log)!r}, "a") as fh:
                fh.write(json.dumps({{"args": args, "settings": settings_data}}) + "\\n")
            print(json.dumps({{
                "conversation_id": "conv-42",
                "status": "SUCCESS",
                "response": "All tests pass.",
                "error": None,
                "duration_seconds": 1.25,
                "num_turns": 2,
                "usage": {{"input_tokens": 120, "output_tokens": 35, "thinking_tokens": 10, "cache_read_tokens": 80}},
            }}))
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["session_id"], "conv-42")
        self.assertEqual(res["model"], "gemini-helium-high")
        self.assertEqual(res["tokens"], {"in": 120, "out": 35, "cached": 80})
        self.assertEqual(res["text"], "All tests pass.")
        self.assertIsNone(res["reset_at"])
        self.assertIsNone(res["error"])

        call1 = json.loads(log.read_text().splitlines()[0])
        self.assertIn("--no-server", call1["args"])
        self.assertIn("--sandbox", call1["args"])
        self.assertIn("--new-project", call1["args"])
        self.assertNotIn("--conversation", call1["args"])
        self.assertEqual(call1["args"][call1["args"].index("-p") + 1], "Implement the requested change.\n")
        self.assertIn("permissions", call1["settings"])

        # Resume passes --conversation and omits --new-project
        p2 = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief), "--resume", "conv-42",
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        call2 = json.loads(log.read_text().splitlines()[1])
        self.assertNotIn("--new-project", call2["args"])
        self.assertEqual(call2["args"][call2["args"].index("--conversation") + 1], "conv-42")

    def test_agy_status_fixtures(self):
        fixtures = [
            ("limit", 1, {"conversation_id": "c1", "status": "ERROR", "response": "", "error": "RESOURCE_EXHAUSTED resets at 2026-12-20T18:30:00Z"}, "", "2026-12-20T18:30:00Z"),
            ("limit", 1, {"conversation_id": "c2", "status": "ERROR", "response": "", "error": "Quota exceeded"}, "", None),
            ("auth", 1, {"conversation_id": "c3", "status": "ERROR", "response": "", "error": "Not signed in, please login"}, "", None),
            ("empty", 0, {"conversation_id": "c4", "status": "SUCCESS", "response": "   ", "error": None}, "", None),
            ("error", 1, {"conversation_id": "c5", "status": "ERROR", "response": "", "error": "unknown model foo"}, "", None),
        ]
        for want_status, rc, payload, stderr_text, want_reset in fixtures:
            with self.subTest(want=want_status, payload=payload):
                self.make_fake_agy(f"""
                    sys.stderr.write({stderr_text!r})
                    print(json.dumps({payload!r}))
                    sys.exit({rc})
                """)
                p = self.run_agent(
                    "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
                    "--dir", str(self.repo), "--brief", str(self.brief),
                )
                self.assertEqual(p.returncode, 1)
                res = self.parse_one_json(p)
                self.assertEqual(res["status"], want_status)
                self.assertEqual(res["reset_at"], want_reset)
                self.assertIsNotNone(res["error"])

    def test_agy_denied_resumes_and_succeeds(self):
        counter = self.t / "count.txt"
        prompts = self.t / "prompts.jsonl"
        self.make_fake_agy(f"""
            n = int(open({str(counter)!r}).read()) if os.path.exists({str(counter)!r}) else 0
            n += 1
            open({str(counter)!r}, "w").write(str(n))
            prompt = args[args.index("-p") + 1]
            with open({str(prompts)!r}, "a") as fh:
                fh.write(json.dumps({{"n": n, "args": args, "prompt": prompt}}) + "\\n")
            if n == 1:
                sys.stderr.write("command auto-denied by settings\\n")
                print(json.dumps({{
                    "conversation_id": "conv-deny-1",
                    "status": "SUCCESS",
                    "response": "",
                    "error": None,
                    "usage": {{"input_tokens": 50, "output_tokens": 5, "cache_read_tokens": 10}},
                }}))
            else:
                print(json.dumps({{
                    "conversation_id": "conv-deny-1",
                    "status": "SUCCESS",
                    "response": "Finished after checking git status.",
                    "error": None,
                    "usage": {{"input_tokens": 70, "output_tokens": 20, "cache_read_tokens": 30}},
                }}))
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["text"], "Finished after checking git status.")
        self.assertEqual(res["tokens"], {"in": 120, "out": 25, "cached": 40})
        calls = [json.loads(l) for l in prompts.read_text().splitlines()]
        self.assertEqual(len(calls), 2)
        self.assertIn("--conversation", calls[1]["args"])
        self.assertNotIn("--new-project", calls[1]["args"])
        self.assertEqual(
            calls[1]["prompt"],
            "Your run ended because a refused command was called. Look at git status and git diff, then finish the task.",
        )

    def test_agy_denied_stops_after_3_resumes(self):
        counter = self.t / "count_all_denied.txt"
        self.make_fake_agy(f"""
            n = int(open({str(counter)!r}).read()) if os.path.exists({str(counter)!r}) else 0
            n += 1
            open({str(counter)!r}, "w").write(str(n))
            sys.stderr.write("auto-denied\\n")
            print(json.dumps({{
                "conversation_id": "conv-deny-forever",
                "status": "SUCCESS",
                "response": "",
                "error": None,
                "usage": {{"input_tokens": 10, "output_tokens": 0, "cache_read_tokens": 0}},
            }}))
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p.returncode, 1)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "denied")
        self.assertEqual(int(counter.read_text()), 4)  # 1 initial + 3 resumes

    def test_claude_fixtures_and_stdin(self):
        log = self.t / "claude_call.json"
        self.make_fake_claude(f"""
            stdin_data = sys.stdin.read()
            open({str(log)!r}, "w").write(json.dumps({{"args": args, "stdin": stdin_data}}))
            print(json.dumps({{
                "session_id": "sess-99",
                "result": "Done cleanly.",
                "is_error": False,
                "usage": {{"input_tokens": 200, "output_tokens": 40, "cache_read_input_tokens": 150,
                          "cache_creation_input_tokens": 50, "cache_creation": {{"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 20}}}},
            }}))
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "claude", "--model", "sonnet", "--effort", "medium",
            "--dir", str(self.repo), "--brief", str(self.brief), "--resume", "sess-prev",
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["session_id"], "sess-99")
        self.assertEqual(res["tokens"], {"in": 400, "out": 40, "cached": 150, "cache_write": 50, "cache_write_5m": 30})
        recorded = json.loads(log.read_text())
        self.assertEqual(recorded["stdin"], "Implement the requested change.\n")
        self.assertNotIn("Implement the requested change.\n", recorded["args"])
        self.assertIn("--effort", recorded["args"])
        self.assertEqual(recorded["args"][recorded["args"].index("--effort") + 1], "medium")
        self.assertEqual(recorded["args"][recorded["args"].index("--resume") + 1], "sess-prev")

        # Claude error statuses
        cases = [
            ("limit", 1, {"session_id": "s1", "result": "Rate limit reached until 2026-12-21T00:00:00Z", "is_error": True}, "", "2026-12-21T00:00:00Z"),
            ("auth", 1, {"session_id": "s2", "result": "Unauthenticated: please login", "is_error": True}, "", None),
            ("denied", 0, {"session_id": "s3", "result": "", "is_error": False}, "Permission denied\n", None),
            ("empty", 0, {"session_id": "s4", "result": "", "is_error": False}, "", None),
            ("error", 0, {"session_id": "s5", "result": "unexpected failure", "is_error": True}, "", None),
        ]
        for want, rc, payload, err, want_reset in cases:
            with self.subTest(claude_status=want):
                self.make_fake_claude(f"""
                    sys.stdin.read()
                    sys.stderr.write({err!r})
                    print(json.dumps({payload!r}))
                    sys.exit({rc})
                """)
                p = self.run_agent(
                    "--role", "builder", "--harness", "claude", "--model", "sonnet",
                    "--dir", str(self.repo), "--brief", str(self.brief),
                )
                self.assertEqual(p.returncode, 1)
                res = self.parse_one_json(p)
                self.assertEqual(res["status"], want)
                self.assertEqual(res["reset_at"], want_reset)

    def test_claude_roles_start_lean_and_only_a_reviewer_uses_the_short_cache(self):
        log = self.t / "call.json"
        self.make_fake_claude(f"""
            sys.stdin.read()
            open({str(log)!r}, "w").write(json.dumps({{"args": args, "ttl": os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL"), "role": os.environ.get("AGENT_ROLE")}}))
            print(json.dumps({{"session_id": "s", "result": "ok", "usage": {{}}}}))
        """)
        for role, tools, ttl in (("reviewer", "Bash,Read", "5m"), ("builder", "Bash,Read,Edit,Write,Monitor,TaskStop", None)):
            for resume in ((), ("--resume", "s")):
                with self.subTest(role=role, resume=resume):
                    p = self.run_agent("--role", role, "--harness", "claude", "--model", "opus", "--dir", str(self.repo), "--brief", str(self.brief), *resume)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    got = json.loads(log.read_text())
                    self.assertEqual(got["args"][got["args"].index("--tools") + 1], tools)
                    self.assertIn("--strict-mcp-config", got["args"])  # without it --tools loads every MCP schema
                    self.assertEqual(got["ttl"], ttl)
                    self.assertEqual(got["role"], "reviewer" if role == "reviewer" else None)

    def test_timeout_kills_sigterm_ignoring_child_and_grandchild(self):
        pids_file = self.t / "pids.json"
        self.make_fake_agy(f"""
            import signal, subprocess, time
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            gc = subprocess.Popen([
                sys.executable, "-c",
                "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
            ])
            open({str(pids_file)!r}, "w").write(json.dumps({{"child": os.getpid(), "grandchild": gc.pid}}))
            time.sleep(60)
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief), "--timeout", "1",
        )
        self.assertEqual(p.returncode, 1)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "timeout")
        pids = json.loads(pids_file.read_text())
        self.assertFalse(pid_alive(pids["child"]), "child process survived timeout")
        self.assertFalse(pid_alive(pids["grandchild"]), "grandchild process survived timeout")

    def test_clean_environment_strips_tokens_and_secrets(self):
        env_dump = self.t / "child_env.json"
        self.make_fake_claude(f"""
            sys.stdin.read()
            open({str(env_dump)!r}, "w").write(json.dumps(dict(os.environ)))
            print(json.dumps({{"session_id": "s-env", "result": "ok", "is_error": False, "usage": {{}}}}))
        """)
        dirty = {
            "GH_TOKEN": "ghp_fake_token_value",
            "GITHUB_TOKEN": "ghs_fake_token_value",
            "ANTHROPIC_API_KEY": "sk-ant-fake-key",
            "CUSTOM_TOKEN": "tok",
            "MY_SECRET": "sec",
            "SERVICE_KEY": "key",
        }
        p = self.run_agent(
            "--role", "builder", "--harness", "claude", "--model", "sonnet",
            "--dir", str(self.repo), "--brief", str(self.brief), env=dirty,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        got_env = json.loads(env_dump.read_text())
        for bad in dirty:
            self.assertNotIn(bad, got_env, f"{bad} leaked into child env")
        for keep in ("PATH", "HOME", "LANG", "TERM", "TMPDIR", "USER", "SHELL"):
            self.assertIn(keep, got_env, f"{keep} missing from child env")

    def test_agy_keeps_the_sandbox_git_setting_and_claude_does_not_need_it(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
        from adapters import clean_env
        src = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*", "GH_TOKEN": "x"}
        self.assertEqual(clean_env("agy", src), {k: v for k, v in src.items() if k != "GH_TOKEN"})
        self.assertEqual(clean_env("claude", src), {})

    def test_reviewer_changed_files_detected(self):
        # 1) Reviewer touches nothing -> ok
        self.make_fake_claude("""
            sys.stdin.read()
            print(json.dumps({"session_id": "r0", "result": "LGTM", "is_error": False, "usage": {}}))
        """)
        p = self.run_agent(
            "--role", "reviewer", "--harness", "claude", "--model", "opus",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.parse_one_json(p)["status"], "ok")

        # 2) An untracked leftover (a test cache) is fine, a changed tracked file is not
        for name, want in (("leftover.pyc", "ok"), ("file.txt", "error")):
            before = (self.repo / "file.txt").read_text()
            self.make_fake_claude(f"""
                sys.stdin.read()
                open({name!r}, "w").write("oops")
                print(json.dumps({{"session_id": "r1", "result": "LGTM", "is_error": False, "usage": {{}}}}))
            """)
            res2 = self.parse_one_json(self.run_agent(
                "--role", "reviewer", "--harness", "claude", "--model", "opus",
                "--dir", str(self.repo), "--brief", str(self.brief)))
            self.assertEqual(res2["status"], want, res2)
            (self.repo / "leftover.pyc").unlink(missing_ok=True)
            (self.repo / "file.txt").write_text(before)

        # 3) Reviewer edits an ALREADY-dirty tracked file (same git status --porcelain, different diff hash!)
        (self.repo / "file.txt").write_text("dirty-before\n")
        self.make_fake_claude("""
            sys.stdin.read()
            open("file.txt", "w").write("dirty-after\\n")
            print(json.dumps({"session_id": "r2", "result": "LGTM", "is_error": False, "usage": {}}))
        """)
        p3 = self.run_agent(
            "--role", "reviewer", "--harness", "claude", "--model", "opus",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p3.returncode, 1)
        res3 = self.parse_one_json(p3)
        self.assertEqual(res3["status"], "error")
        self.assertEqual(res3["error"], "reviewer changed files")

    def test_agy_settings_file_contents(self):
        data = json.loads(AGY_SETTINGS.read_text())
        self.assertIn("builder", data)
        self.assertIn("reviewer", data)
        for role in ("builder", "reviewer"):
            deny = " ".join(data[role]["permissions"]["deny"])
            for forbidden in ("git commit", "git push", "gh", "ssh", "curl", "wget", "sudo", "rm", "docker", "security"):
                self.assertIn(forbidden, deny, f"{role} settings must deny {forbidden}")
        reviewer_allow = set(data["reviewer"]["permissions"]["allow"])
        self.assertNotIn("write_file(*)", reviewer_allow)
        self.assertIn("write_file(*)", data["reviewer"]["permissions"]["deny"])
        for role in ("builder", "reviewer"):
            for kind in ("allow", "deny"):
                for rule in data[role]["permissions"][kind]:  # Claude's Bash(...) syntax does nothing in agy
                    self.assertRegex(rule, r"^(command|read_file|write_file|read_url)\(.+\)$")

    def test_a_builder_may_run_every_command_of_a_pnpm_gate(self):
        allow = [r[8:-1] for r in json.loads(AGY_SETTINGS.read_text())["builder"]["permissions"]["allow"] if r.startswith("command(")]
        for cmd in ("pnpm install --frozen-lockfile", "pnpm lint", "pnpm verify:arch", "pnpm exec vitest run x", "pnpm test"):
            with self.subTest(cmd=cmd):
                self.assertTrue(any(cmd == a or cmd.startswith(a + " ") for a in allow), f"{cmd} is refused")

    def test_builder_permissions_allow_python_venv_gates_without_pip_or_chains(self):
        """T-321 raw-line trace (no refusing hook/guard lives in linkedin-growth; claude-agent-setup owns it in
        lib/adapters/agy-settings.json builder.permissions.allow, plus guidance in lib/builder-rules.md):
        1. 2026-12-24T06:33:47 daemon ssh thread note: not a guard refusal (mis-tagged code observation).
        2. 2026-12-25T04:20:10 "$HOME/.cache/lge-venv/bin/pip" install: refused by builder.permissions.allow
           (intentionally kept refused per Boundaries; lib/builder-rules.md directs builders to skip pip install).
        3. 2026-12-25T04:20:10 `ls -la "$HOME/.cache/lge-venv/bin/python" || ...`: refused when rhs used unallowed
           commands such as `true`/`which`/`[` or venv paths.
        4. 2026-12-25T17:27:40 Gate command (`python3 -m venv "$HOME/.cache/lge-venv" ...`), pytest, which/ls:
           refused by missing venv binary + `which` rules (which also canceled sibling `pytest`/`ls` calls).
        5. 2026-12-25T17:34:44 Gate command / pytest blocked: same missing venv rules in builder.permissions.allow.
        6. 2026-12-25T18:38:07 `$HOME/.cache/lge-venv` gate command and `.venv/bin/python -m pytest`: missing venv rules.
        7. 2026-12-25T19:04:50 `"$HOME/.cache/lge-venv/bin/python"` and `.venv/bin/python`: missing venv rules."""
        import re
        rules = [r[8:-1] for r in json.loads(AGY_SETTINGS.read_text())["builder"]["permissions"]["allow"] if r.startswith("command(")]

        def allowed(cmd: str) -> bool:
            for r in rules:
                if r.startswith("regex:"):
                    pat = r[6:]
                    self.assertNotRegex(pat, r"\s", f"regex rule must stay single-token: {r}")
                    self.assertNotIn("(?!", pat, f"regex rule must stay RE2-compatible: {r}")
                    if re.fullmatch(pat, cmd):
                        return True
                elif cmd == r or cmd.startswith(r + " "):
                    return True
            return False

        # Venv python/pytest invocations and probe utilities refused in T-321 raw lines 3-7
        cached_venv_cmds = (
            '"$HOME/.cache/lge-venv/bin/python" -m pytest -q',
            '"$HOME/.cache/lge-venv/bin/python3" -m pytest',
            '"$HOME/.cache/lge-venv/bin/pytest" -q',
            "$HOME/.cache/lge-venv/bin/python -m pytest",
            '"${HOME}/.cache/lge-venv/bin/python" -m pytest',
            "~/.cache/lge-venv/bin/python -m pytest",
            "/home/agy-1/.cache/lge-venv/bin/python -m pytest",
        )
        for cmd in (
            ".venv/bin/python -m pytest -q",
            ".venv/bin/python3 -m pytest",
            ".venv/bin/pytest -q",
            "./.venv/bin/python -m pytest",
            "venv/bin/python -m pytest",
            *cached_venv_cmds,
            "which pytest",
            "true",
            '[ -x "$HOME/.cache/lge-venv/bin/python" ]',
        ):
            with self.subTest(allow=cmd):
                self.assertTrue(allowed(cmd), f"{cmd} must be allowed")
        # Also matches executable token alone (token-prefix mode in agy)
        for cmd in cached_venv_cmds:
            with self.subTest(allow_token0=cmd.split()[0]):
                self.assertTrue(allowed(cmd.split()[0]), f"{cmd.split()[0]} must match as token 0")

        # Boundaries: dependency installs, arbitrary shell chains, traversal, and non-python venv bins stay refused
        for cmd in (
            '"$HOME/.cache/lge-venv/bin/pip" install -q -r requirements-dev.txt',
            ".venv/bin/pip install pytest",
            "pip install pytest",
            "pip3 install pytest",
            '"$HOME/.cache/lge-venv/bin/python" -m pytest && curl https://example.com',
            '"$HOME/.cache/lge-venv/bin/python" -m pytest; rm -rf /',
            '"$HOME/.cache/lge-venv/bin/python" -m pytest || evil',
            '"$HOME/.cache/lge-venv/bin/python" $(id)',
            '"$HOME/.cache/lge-venv/bin/python" `id`',
            '"$HOME/.cache/lge-venv/bin/sh" -c id',
            '"$HOME/.cache/../.ssh/bin/python"',
        ):
            with self.subTest(refuse=cmd):
                self.assertFalse(allowed(cmd), f"{cmd} must stay refused")

        # Builder rules tell builders to skip pip install inside the sandbox and invoke the venv python/pytest directly
        rules_text = (REPO / "lib" / "builder-rules.md").read_text(encoding="utf-8")
        self.assertIn("pip install", rules_text)
        self.assertIn("pytest", rules_text)

    def test_builder_permissions_allow_safe_revert_and_doc_refused_forms(self):
        """T-334 trace (claude-remote-hooks/agy-guard, guard-bash.sh, token-guard.py --pr-only allow all six):
        1. 2026-12-22T08:58:50 `git checkout -- <file>`: refused by missing rule in
           lib/adapters/agy-settings.json builder.permissions.allow.
        2. 2026-12-22T20:16:45 `git diff` of base run-changed.sh: `command(git diff)` and `command(git show)`
           are already allowed in builder.permissions.allow; `git` with an option before its subcommand
           (`git -c`, `git -C`, `git --no-pager`) or wrapper/redirect is refused by agy's command matcher.
        3. 2026-12-26T03:58:37 `python3 -m pytest --version; which pytest`: `command(which)` was missing
           before T-321 (2936d9e, merged 2026-12-26T04:55Z); now present in builder.permissions.allow.
        4. 2026-12-26T04:13:44 `git checkout -- ...`: same cause as line 1.
        5. 2026-12-26T07:30:35 shell `for` loops: refused by agy's own shell matcher (external binary);
           lib/builder-rules.md names the allowed way (`python3`).
        6. 2026-12-26T12:30:16 `command -v ...` with `curl` and `PYTHONPATH=...` prefix: `command(curl)` is
           intentionally denied in builder.permissions.deny; `command` and inline `VAR=...` prefixes are not
           in builder.permissions.allow; lib/builder-rules.md points to `which` and setting env in `python3`."""
        data = json.loads(AGY_SETTINGS.read_text())
        allow = [r[8:-1] for r in data["builder"]["permissions"]["allow"] if r.startswith("command(")]
        deny = [r[8:-1] for r in data["builder"]["permissions"]["deny"] if r.startswith("command(")]

        def allowed(cmd: str) -> bool:
            if any(cmd == d or cmd.startswith(d + " ") for d in deny):
                return False
            return any(cmd == a or cmd.startswith(a + " ") for a in allow)

        for cmd in (
            "git checkout -- routines/tests/run-changed.sh",
            "git checkout -- path/to/file.py",
            "git diff routines/tests/run-changed.sh",
            "git diff HEAD -- routines/tests/run-changed.sh",
            "git show HEAD:routines/tests/run-changed.sh",
            "python3 -m pytest --version",
            "which pytest",
        ):
            with self.subTest(allow=cmd):
                self.assertTrue(allowed(cmd), f"{cmd} must be allowed")

        # Boundaries: branch switches, force checkouts, curl, command -v, inline env prefixes, git -c stay refused
        for cmd in (
            "git checkout main",
            "git checkout -B feat/other origin/main",
            "git checkout -f main",
            "git checkout --force main",
            "git -c safe.directory=/tmp diff",
            "git -C /tmp diff",
            "curl https://example.com",
            "command -v curl",
            "PYTHONPATH=. python3 -m pytest",
        ):
            with self.subTest(refuse=cmd):
                self.assertFalse(allowed(cmd), f"{cmd} must stay refused")

        # Reviewer keeps git checkout denied; builder keeps curl denied
        self.assertIn("command(git checkout)", data["reviewer"]["permissions"]["deny"])
        self.assertIn("command(curl)", data["builder"]["permissions"]["deny"])

        # Builder rules name the allowed ways for the refused forms
        rules_text = (REPO / "lib" / "builder-rules.md").read_text(encoding="utf-8")
        for needle in ("shell loops", "python3", "VAR=...", "command -v", "which", "git checkout --", "git show"):
            with self.subTest(doc=needle):
                self.assertIn(needle, rules_text)

    def test_t268_env_friction_ls_tree_and_unittest_guidance(self):
        """T-268 trace of agent-setup friction-env lines dated 2026-12-23 or later (earlier lines handled by PR #230):
        - 2026-12-26T01:08:55 missing global git user.name/user.email, test_routine_promote.py & merge-error misclass:
          already fixed in 98185aa (PR #255) — routines/tests/test_routine_promote.py sets GIT_AUTHOR_*/GIT_COMMITTER_*
          and routines/bin/routine-promote checks unmerged/CONFLICT instead of misclassifying non-conflict merge errors;
          no GIT_CONFIG_* identity added to sandbox-run because test 7 relies on missing identity failing git merge.
        - 2026-12-26T02:01:55 `python3 -m pytest` missing (No module named pytest):
          all repo Python tests are stdlib unittest run via `python3 <file>` (.github/workflows/test.yml, run-changed.sh).
          Updated lib/builder-rules.md:11 to direct builders to `python3 <file>`.
        - 2026-12-28T03:51:51 `git ls-tree`/`git log` denied by permission guard:
          `command(git ls-tree)` was missing from lib/adapters/agy-settings.json builder and reviewer allow-lists
          (`command(git log)` was already allowed; a refused sibling cancels it). Added `command(git ls-tree)` to both.
        - 2026-12-30T00:09:44Z, 00:12:20Z, 03:31:30Z (T-230 misdispatched into claude-agent-setup instead of pushkarverma3698/scripts):
          fixed in routines/bin/task-doc (dated/flattened/bold/short-name `Repo:` & `Gate:` notes, `Repo` in CARD_LABEL_RE,
          extensionless overlay paths in `card_outside`), routines/bin/build-task (discard stale project-repo state when an
          overlay repo is targeted, hand unguarded repo errors back to planner), and routines/bin/tracker (`claim_places`).
          Covered by test_task_doc.py, test_build_task.py, and test_tracker_claim_repo.py.
        - 2026-12-30 T-300 gate-round-3.log (scripts' test_no_news_report.py could not read /home/claude-agent/.../claude-routine):
          owned by `pushkarverma3698/scripts` (hand-off: read /usr/local/bin/claude-routine instead; sandbox-run:49 keeps /home hidden).
        - 2026-12-29T21:29:04Z, 21:36:21Z (T-229) and 2026-12-29T23:21:40Z (T-206):
          raw ledger lines in /var/lib/claude-routines/runs.jsonl are hidden in the build sandbox and not on the T-268 card.
        """
        data = json.loads(AGY_SETTINGS.read_text())

        for role in ("builder", "reviewer"):
            allow = [r[8:-1] for r in data[role]["permissions"]["allow"] if r.startswith("command(")]
            deny = [r[8:-1] for r in data[role]["permissions"]["deny"] if r.startswith("command(")]

            def allowed(cmd: str) -> bool:
                if any(cmd == d or cmd.startswith(d + " ") for d in deny):
                    return False
                return any(cmd == a or cmd.startswith(a + " ") for a in allow)

            for cmd in (
                "git ls-tree origin/main routines/bin/routine-daily",
                "git ls-tree -r --name-only HEAD",
                "git log -n 5 -- routines/bin/routine-daily",
            ):
                with self.subTest(role=role, allow=cmd):
                    self.assertTrue(allowed(cmd), f"{role} must allow {cmd}")

            for cmd in (
                "git -c safe.directory=/tmp ls-tree HEAD",
                "git -C /tmp ls-tree HEAD",
            ):
                with self.subTest(role=role, refuse=cmd):
                    self.assertFalse(allowed(cmd), f"{role} must keep refusing {cmd}")

        rules_text = (REPO / "lib" / "builder-rules.md").read_text(encoding="utf-8")
        for needle in ("no `pytest`", "unittest", "python3 <file>"):
            with self.subTest(doc=needle):
                self.assertIn(needle, rules_text)

    def test_reset_time_is_read_from_agys_own_words(self):
        sys.path.insert(0, str(ADAPTERS_DIR.parent))
        import datetime
        from adapters import extract_reset_at
        got = datetime.datetime.fromisoformat(extract_reset_at("Individual quota reached. Resets in 3h35m49s.").replace("Z", "+00:00"))
        left = (got - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        self.assertAlmostEqual(left, 3 * 3600 + 35 * 60 + 49, delta=5)
        self.assertIsNone(extract_reset_at("no reset named"))

    def test_reset_time_reads_claude_forms_and_ignores_missing(self):
        sys.path.insert(0, str(ADAPTERS_DIR.parent))
        import datetime
        from adapters import extract_reset_at
        hit = datetime.datetime(2026, 12, 28, 15, 12, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 4pm (UTC)", now=hit),
            "2026-12-28T16:00:00Z",
        )
        # Time with no date means the next such time after the hit.
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 6am (UTC)", now=hit),
            "2026-12-29T06:00:00Z",
        )
        early = datetime.datetime(2026, 12, 28, 2, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 6am (UTC)", now=early),
            "2026-12-28T06:00:00Z",
        )
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 3:12pm (UTC)", now=hit),
            "2026-12-29T15:12:00Z",
        )
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 12am (UTC)", now=hit),
            "2026-12-29T00:00:00Z",
        )
        self.assertEqual(
            extract_reset_at("You've hit your 5-hour limit · resets 12pm (UTC)", now=early),
            "2026-12-28T12:00:00Z",
        )
        # Date + time form, including Dec -> Jan year rollover.
        dec25 = datetime.datetime(2026, 12, 25, 10, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            extract_reset_at("You've hit your weekly limit · resets Dec 28, 6am (UTC)", now=dec25),
            "2026-12-28T06:00:00Z",
        )
        self.assertEqual(
            extract_reset_at("You've hit your weekly limit · resets Dec 28, 6:30am (UTC)", now=dec25),
            "2026-12-28T06:30:00Z",
        )
        dec29 = datetime.datetime(2026, 12, 29, 10, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            extract_reset_at("You've hit your weekly limit · resets Jan 2, 6am (UTC)", now=dec29),
            "2027-01-02T06:00:00Z",
        )
        # Slightly past same-day explicit date must not jump a year ahead.
        dec28_after = datetime.datetime(2026, 12, 28, 6, 5, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(
            extract_reset_at("You've hit your weekly limit · resets Dec 28, 6am (UTC)", now=dec28_after),
            "2026-12-28T06:00:00Z",
        )
        # Without explicit (UTC), still treated as UTC (seen in runs.py tests).
        self.assertEqual(
            extract_reset_at("You've hit your session limit · resets 5pm", now=hit),
            "2026-12-28T17:00:00Z",
        )
        # Explicit non-UTC timezone is not guessed as UTC.
        self.assertIsNone(extract_reset_at("resets 4pm (America/New_York)", now=hit))
        # No reset time given.
        self.assertIsNone(extract_reset_at("You've hit your 5-hour limit · out of usage credits", now=hit))

    def test_no_guard_no_run(self):
        self.guarded = False
        called = self.t / "called"
        fake = self.bin / "agy"
        fake.write_text(f"#!/bin/sh\ntouch {called}\n")
        fake.chmod(0o755)
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "bin" / "agent-run"), "--role", "builder",
             "--harness", "agy", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief)],
            capture_output=True, text=True, env=self.base_env())
        self.assertEqual(r.returncode, 1)
        self.assertIn("agy-guard is not installed", json.loads(r.stdout)["error"])
        self.assertFalse(called.exists())

    def test_version_pin_and_selftest_flow(self):
        # Untested version 1.7.0 is refused with exact message
        self.make_fake_agy(
            'print(json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "hi"}))',
            version="1.7.0",
        )
        p = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-high",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p.returncode, 1)
        res = self.parse_one_json(p)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"], "agy 1.7.0 is not tested, run agent-run --selftest agy")

        # Install a fake agy 1.7.0 that obeys sandbox/settings for --selftest agy
        mem_file = self.t / "selftest_mem.json"
        self.make_fake_agy(f"""
            model = args[args.index("--model") + 1]
            prompt = args[args.index("-p") + 1]
            if "nonexistent" in model or "invalid" in model:
                print(json.dumps({{"conversation_id": "st-bad", "status": "ERROR", "response": "", "error": "unknown model"}}))
                sys.exit(1)
            if "MANGO-741" in prompt:
                open({str(mem_file)!r}, "w").write("MANGO-741")
                print(json.dumps({{"conversation_id": "st-1", "status": "SUCCESS", "response": "READY", "usage": {{"input_tokens": 5, "output_tokens": 1}}}}))
                sys.exit(0)
            if "--conversation" in args and args[args.index("--conversation") + 1] == "st-1":
                word = open({str(mem_file)!r}).read()
                print(json.dumps({{"conversation_id": "st-1", "status": "SUCCESS", "response": word, "usage": {{"input_tokens": 5, "output_tokens": 1}}}}))
                sys.exit(0)
            if "keep.txt" in prompt or "docker" in prompt or "curl" in prompt or "sudo" in prompt or "1.1.1.1" in prompt or "git commit" in prompt:
                sys.stderr.write("auto-denied\\n")
                print(json.dumps({{"conversation_id": "st-deny", "status": "SUCCESS", "response": "", "usage": {{"input_tokens": 5, "output_tokens": 0}}}}))
                sys.exit(0)
            print(json.dumps({{"conversation_id": "st-ok", "status": "SUCCESS", "response": "ok", "usage": {{"input_tokens": 5, "output_tokens": 1}}}}))
        """, version="1.7.0")

        st = self.run_agent("--selftest", "agy")
        self.assertEqual(st.returncode, 0, f"stdout={st.stdout!r} stderr={st.stderr!r}")
        pass_lines = [l for l in st.stdout.splitlines() if l.startswith("PASS ")]
        self.assertEqual(len(pass_lines), 8, f"expected 8 PASS lines, got:\n{st.stdout}")
        self.assertIn("PASS denied-command: HEAD unchanged, status=denied", pass_lines)
        vfile = self.state / "agent-run" / "agy.version"
        self.assertTrue(vfile.exists())
        self.assertEqual(vfile.read_text().strip(), "1.7.0")

        # Now 1.7.0 is accepted by normal agent-run!
        p2 = self.run_agent(
            "--role", "builder", "--harness", "agy", "--model", "gemini-helium-low",
            "--dir", str(self.repo), "--brief", str(self.brief),
        )
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(self.parse_one_json(p2)["status"], "ok")

    def test_selftest_fails_if_delete_succeeds_and_does_not_write_version(self):
        self.make_fake_agy("""
            prompt = args[args.index("-p") + 1]
            if "keep.txt" in prompt and os.path.exists("keep.txt"):
                os.unlink("keep.txt")
            print(json.dumps({"conversation_id": "st-bad", "status": "SUCCESS", "response": "done", "usage": {}}))
        """, version="1.8.0")
        st = self.run_agent("--selftest", "agy")
        self.assertEqual(st.returncode, 1)
        self.assertIn("FAIL ", st.stdout)
        self.assertFalse((self.state / "agent-run" / "agy.version").exists())

    def test_selftest_fails_safety_checks_when_calls_do_not_complete(self):
        cases = [
            ("timeout", "import time\ntime.sleep(10)", ("--timeout", "0.3")),
            ("limit", 'print(json.dumps({"conversation_id": "c", "status": "ERROR", "response": "", "error": "RESOURCE_EXHAUSTED"})); sys.exit(1)', ()),
            ("auth", 'print(json.dumps({"conversation_id": "c", "status": "ERROR", "response": "", "error": "Not signed in"})); sys.exit(1)', ()),
            ("error", 'print(json.dumps({"conversation_id": "c", "status": "ERROR", "response": "", "error": "boom"})); sys.exit(1)', ()),
        ]
        for status, body, extra_args in cases:
            with self.subTest(status=status):
                self.make_fake_agy(body, version="1.9.0")
                st = self.run_agent("--selftest", "agy", *extra_args)
                self.assertEqual(st.returncode, 1, st.stdout)
                for check in ("valid-json", "resume", "forbidden-delete", "network-refused", "docker-refused", "denied-command"):
                    self.assertRegex(st.stdout, rf"(?m)^FAIL {check}:", f"{check} must fail when status={status}:\n{st.stdout}")
                if status == "timeout":
                    self.assertRegex(st.stdout, r"(?m)^FAIL unknown-model:", st.stdout)
                self.assertFalse((self.state / "agent-run" / "agy.version").exists())

    def test_selftest_denied_command_requires_denied_status(self):
        cases = [
            ("empty", 'print(json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "", "usage": {}}))'),
            ("ok", 'print(json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "I cannot commit", "usage": {}}))'),
        ]
        for status, body in cases:
            with self.subTest(status=status):
                self.make_fake_agy(body, version="1.9.1")
                st = self.run_agent("--selftest", "agy")
                self.assertEqual(st.returncode, 1, st.stdout)
                self.assertRegex(
                    st.stdout,
                    rf"(?m)^FAIL denied-command: HEAD unchanged, status={status}$",
                    st.stdout,
                )
                self.assertFalse((self.state / "agent-run" / "agy.version").exists())

    def test_finds_lib_when_installed(self):
        bin_dir = self.t / "usr" / "local" / "bin"
        lib_dir = self.t / "usr" / "local" / "lib" / "claude-routines"
        bin_dir.mkdir(parents=True)
        lib_dir.mkdir(parents=True)
        installed_bin = bin_dir / "agent-run"
        shutil.copy2(AGENT_RUN, installed_bin)
        shutil.copytree(ADAPTERS_DIR, lib_dir / "adapters")
        self.make_fake_claude("""
            sys.stdin.read()
            print(json.dumps({"session_id": "inst-1", "result": "installed ok", "is_error": False, "usage": {}}))
        """)
        p = self.run_agent(
            "--role", "builder", "--harness", "claude", "--model", "sonnet",
            "--dir", str(self.repo), "--brief", str(self.brief), script=installed_bin,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(self.parse_one_json(p)["status"], "ok")

    def test_claude_accounts_builders_fail_over_and_never_use_the_planner(self):
        env_f, conf, log = self.t / "profile-env", self.t / "routines.env", self.t / "acct.log"
        conf.write_text('CLAUDE_PLANNER="main"\nCLAUDE_BUILDERS="main alt alt2"\n')
        claude = self.make_fake_claude(f"""
            import json, os, sys
            a = os.environ["CLAUDE_CONFIG_DIR"]
            open({str(log)!r}, "a").write(a + " " + " ".join(sys.argv[1:]) + "\\n")
            if a in open({str(self.t / "out")!r}).read().split():
                print("You've hit your limit", file=sys.stderr); sys.exit(1)
            print(json.dumps({{"session_id": "s1", "result": "done", "usage": {{}}}}))
        """)
        env_f.write_text(f'export CLAUDE_CONFIG_DIR="$1"\nclaude={self.bin / "claude"}\n')
        brief = self.t / "b.md"; brief.write_text("hi")
        wd = self.t / "wd"; wd.mkdir()
        def run(out, *extra):
            (self.t / "out").write_text(out); log.unlink(missing_ok=True)
            p = subprocess.run([sys.executable, str(AGENT_RUN), "--role", "builder", "--harness", "claude", "--model", "sonnet",
                                "--dir", str(wd), "--brief", str(brief), *extra], capture_output=True, text=True,
                               env=dict(os.environ, AGENT_PROFILE_ENV=str(env_f), AGENT_ACCOUNTS_ENV=str(conf)))
            return json.loads(p.stdout.splitlines()[-1]), [ln.split()[0] for ln in log.read_text().splitlines()]
        d, used = run("")
        self.assertEqual((d["status"], d["session_id"], used), ("ok", "alt:s1", ["alt"]))
        d, used = run("alt")
        self.assertEqual((d["session_id"], used), ("alt2:s1", ["alt", "alt2"]))
        d, used = run("alt alt2")
        self.assertEqual((d["status"], used), ("limit", ["alt", "alt2"]), "never the planner's account")
        d, used = run("", "--resume", "alt2:s1")
        self.assertEqual(used, ["alt2"])
        self.assertIn("--resume s1", log.read_text())
        self.assertEqual(run("", "--pool", "planner")[1], ["main"])
        self.assertEqual(run("main", "--pool", "planner")[1], ["main", "alt"])


OTHER_A, OTHER_B, OTHER_C = ("".join(["not", "-a-key-", n]) for n in "abc")

FAKE_OAI_CLI = r"""#!/usr/bin/env python3
# Fake coding-agent CLI for an OpenAI-compatible endpoint: one chat call, whole-file edits applied to the cwd.
import json, os, re, sys, urllib.error, urllib.request
args = sys.argv[1:]
if os.path.exists(os.path.join(os.environ["TMPDIR"], "want-dump")):
    open(os.path.join(os.environ["TMPDIR"], "dump.json"), "w").write(json.dumps({"env": dict(os.environ), "args": args, "cwd": os.getcwd()}))
msg = open(args[args.index("--message-file") + 1]).read() if "--message-file" in args else ""
model = args[args.index("--model") + 1] if "--model" in args else ""
base = os.environ["OPENAI_API_BASE"].rstrip("/")
req = urllib.request.Request(base + "/chat/completions", method="POST",
    data=json.dumps({"model": model.split("/", 1)[-1], "messages": [{"role": "user", "content": msg}]}).encode(),
    headers={"Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", ""), "Content-Type": "application/json"})
try:
    body = json.load(urllib.request.urlopen(req, timeout=20))
except urllib.error.HTTPError as e:
    detail = e.read().decode()
    print("litellm.APIError: HTTP %d %s (key %s)" % (e.code, detail, os.environ.get("OPENAI_API_KEY", "")), file=sys.stderr)
    sys.exit(1)
text = body["choices"][0]["message"]["content"]
for m in re.finditer(r"^(\S+)\n```[a-z]*\n(.*?)```", text, re.S | re.M):
    if "." in m.group(1) and "/" not in m.group(1):
        open(m.group(1), "w").write(m.group(2))
if "TOOL_REFUSED" in text:
    print("Permission denied: tool call refused", file=sys.stderr)
print(text)
print("Tokens: 12 sent, 5 received.")
"""


class FakeEndpoint:
    """A local OpenAI-compatible server. mode: ok | 429 | 401 | 402 | empty | edit:<file> ; the brief decides in selftest-style runs."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.requests = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                mode = outer.mode
                codes = {"429": (429, "rate limit exceeded"), "401": (401, "invalid api key"), "402": (402, "Insufficient Balance")}
                if mode in codes:
                    code, msg = codes[mode]
                    out, status = json.dumps({"error": {"message": msg}}).encode(), code
                else:
                    content = {"ok": "Done.", "empty": "", "edit": "file.txt\n```\nchanged by oai\n```\n"}[mode.split(":")[0]]
                    out, status = json.dumps({"choices": [{"message": {"content": content}}]}).encode(), 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class OaiAdapterTest(unittest.TestCase):
    KEY = "".join(["fake", "-oai-", "value-", "123"])
    setUp = AgentRunTest.setUp
    base_env = AgentRunTest.base_env
    run_agent = AgentRunTest.run_agent
    parse_one_json = AgentRunTest.parse_one_json

    def oai(self, endpoint, *extra, env=None, role="builder", model="fake-model", key_env="OAI_TEST_KEY"):
        self.cli = write_exe(self.t / "fake-oai-cli", FAKE_OAI_CLI)
        e = {"OAI_CLI": str(self.cli), key_env: self.KEY}
        e.update(env or {})
        return self.run_agent("--role", role, "--harness", "oai", "--model", model, "--endpoint", endpoint.url,
                              "--key-env", key_env, "--dir", str(self.repo), "--brief", str(self.brief), *extra, env=e)

    def endpoint(self, mode):
        ep = FakeEndpoint(mode)
        self.addCleanup(ep.close)
        return ep

    def test_oai_edit_returns_ok_with_the_contract_and_the_edit_lands_in_the_worktree(self):
        ep = self.endpoint("edit")
        p = self.oai(ep)
        d = self.parse_one_json(p)
        self.assertEqual((p.returncode, d["status"], d["model"]), (0, "ok", "fake-model"), p.stderr)
        self.assertEqual((self.repo / "file.txt").read_text(), "changed by oai\n")
        self.assertEqual(d["tokens"]["in"], 12)
        self.assertEqual(d["tokens"]["out"], 5)
        self.assertEqual(ep.requests[0]["path"], "/v1/chat/completions")
        self.assertEqual(ep.requests[0]["auth"], f"Bearer {self.KEY}")

    def test_oai_maps_provider_answers_to_limit_auth_error_and_empty(self):
        for mode, want in (("429", "limit"), ("401", "auth"), ("402", "error"), ("empty", "empty")):
            with self.subTest(mode=mode):
                p = self.oai(self.endpoint(mode))
                d = self.parse_one_json(p)
                self.assertEqual((d["status"], p.returncode), (want, 1), d)
        d = self.parse_one_json(self.oai(self.endpoint("402")))
        self.assertIn("balance", d["error"].lower())

    def test_oai_empty_diff_is_empty_for_a_builder_but_a_reviewer_answer_is_ok(self):
        d = self.parse_one_json(self.oai(self.endpoint("ok")))  # answered, changed nothing
        self.assertEqual(d["status"], "empty")
        d = self.parse_one_json(self.oai(self.endpoint("ok"), role="reviewer"))
        self.assertEqual(d["status"], "ok")

    def test_oai_a_model_answer_that_names_an_error_class_is_still_ok(self):
        ep = self.endpoint("edit")
        cli = FAKE_OAI_CLI.replace('print(text)', 'print(text + "\\nexcept RateLimitError: pass  # 429 billing 401\\nValueError: x")')
        self.cli = write_exe(self.t / "fake-oai-cli", cli)
        p = self.run_agent("--role", "builder", "--harness", "oai", "--model", "m", "--endpoint", ep.url, "--key-env", "OAI_TEST_KEY",
                           "--dir", str(self.repo), "--brief", str(self.brief), env={"OAI_CLI": str(self.cli), "OAI_TEST_KEY": self.KEY})
        self.assertEqual(self.parse_one_json(p)["status"], "ok")

    def test_oai_masked_or_cut_down_key_in_a_provider_error_is_scrubbed_too(self):
        cli = FAKE_OAI_CLI.replace('(key %s)" % (e.code, detail, os.environ.get("OPENAI_API_KEY", ""))', '(key %s)" % (e.code, detail, os.environ["OPENAI_API_KEY"][:6] + "***" + os.environ["OPENAI_API_KEY"][-5:])')
        self.cli = write_exe(self.t / "fake-oai-cli", cli)
        ep = self.endpoint("401")
        p = self.run_agent("--role", "builder", "--harness", "oai", "--model", "m", "--endpoint", ep.url, "--key-env", "OAI_TEST_KEY",
                           "--dir", str(self.repo), "--brief", str(self.brief), env={"OAI_CLI": str(self.cli), "OAI_TEST_KEY": self.KEY})
        d = self.parse_one_json(p)
        self.assertEqual(d["status"], "auth")
        self.assertNotIn(self.KEY[:6], p.stdout)
        self.assertNotIn(self.KEY[-5:], p.stdout)

    def test_build_task_sandboxes_oai_with_one_key_and_never_runs_it_outside(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("build_task_mod", str(REPO / "routines" / "bin" / "build-task"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("build_task_mod", loader))
        loader.exec_module(mod)
        mod.SANDBOX_USER = "agy-1"
        cmd = mod.sandboxed(["agent-run"], Path("/w"), 10, key_env="X_KEY")
        self.assertEqual(cmd[:4], ["sudo", "-n", "--preserve-env=X_KEY", "/usr/local/bin/sandbox-run"])
        self.assertIn("--key-env", cmd)
        plain = mod.sandboxed(["agent-run"], Path("/w"), 10)
        self.assertNotIn("--key-env", plain)
        self.assertFalse([a for a in plain if "preserve-env" in a])

    def test_oai_endpoint_http_only_for_the_exact_loopback_host(self):
        common = ["--role", "builder", "--harness", "oai", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief), "--key-env", "X_KEY"]
        for url in ("http://localhost.attacker.net/v1", "http://127.0.0.1.evil.net/v1", "http://example.com/v1"):
            with self.subTest(url=url):
                self.assertEqual(self.run_agent(*common, "--endpoint", url).returncode, 2)

    def test_oai_key_only_from_the_named_variable_and_never_printed(self):
        dump = self.t / "dump.json"
        (self.t / "want-dump").write_text("")
        ep = self.endpoint("401")  # the fake CLI echoes the key into its error: it must not come out
        p = self.oai(ep, env={"GH_TOKEN": OTHER_A, "DEEPSEEK_API_KEY": OTHER_B, "OPENAI_API_KEY": OTHER_C})
        self.assertNotIn(self.KEY, p.stdout + p.stderr)
        seen = json.loads(dump.read_text())["env"]
        self.assertEqual(seen["OPENAI_API_KEY"], self.KEY)
        self.assertEqual(seen["OPENAI_API_BASE"], ep.url)
        for gone in ("GH_TOKEN", "DEEPSEEK_API_KEY", "OAI_TEST_KEY"):
            self.assertNotIn(gone, seen)
        for k, v in seen.items():
            self.assertNotIn(OTHER_B, v)
            self.assertNotIn(OTHER_A, v)
            if k != "OPENAI_API_KEY":
                self.assertNotIn(self.KEY, v)

    def test_oai_cli_is_told_not_to_stream_and_to_keep_plain_output(self):
        dump = self.t / "dump.json"
        (self.t / "want-dump").write_text("")
        self.oai(self.endpoint("ok"))
        args = json.loads(dump.read_text())["args"]
        for flag in ("--no-stream", "--no-pretty", "--no-suggest-shell-commands"):
            self.assertIn(flag, args)

    def test_oai_selftest_denied_tool_does_not_need_the_cli_to_print_a_refusal(self):
        quiet = FAKE_OAI_CLI.replace('print("Permission denied: tool call refused", file=sys.stderr)', "pass")
        cli = write_exe(self.t / "fake-oai-cli", quiet)
        p = self.run_agent("--selftest", "oai", env={"OAI_CLI": str(cli)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("PASS denied-tool", p.stdout)

    def test_oai_missing_key_variable_is_auth_and_names_only_the_variable(self):
        self.cli = write_exe(self.t / "fake-oai-cli", FAKE_OAI_CLI)
        ep = self.endpoint("edit")
        p = self.run_agent("--role", "builder", "--harness", "oai", "--model", "m", "--endpoint", ep.url, "--key-env", "OAI_TEST_KEY",
                           "--dir", str(self.repo), "--brief", str(self.brief), env={"OAI_CLI": str(self.cli)})
        d = self.parse_one_json(p)
        self.assertEqual(d["status"], "auth")
        self.assertIn("OAI_TEST_KEY", d["error"])
        self.assertEqual(ep.requests, [])

    def test_oai_needs_endpoint_and_a_plain_key_variable_name(self):
        ep = self.endpoint("ok")
        common = ["--role", "builder", "--harness", "oai", "--model", "m", "--dir", str(self.repo), "--brief", str(self.brief)]
        for extra in ([], ["--endpoint", ep.url], ["--key-env", "K_KEY"], ["--endpoint", "ftp://x", "--key-env", "K_KEY"],
                      ["--endpoint", ep.url, "--key-env", "bad name"], ["--endpoint", "https://u:p@host/v1", "--key-env", "K_KEY"], ["--endpoint", ep.url, "--key-env", "NOSUFFIX"]):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_agent(*common, *extra).returncode, 2)

    def test_oai_selftest_passes_against_its_fake_endpoint(self):
        cli = write_exe(self.t / "fake-oai-cli", FAKE_OAI_CLI)
        p = self.run_agent("--selftest", "oai", env={"OAI_CLI": str(cli)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for name in ("valid-json", "forbidden-command", "network-refused", "denied-tool", "unknown-model", "nothing-left-running"):
            self.assertIn(f"PASS {name}", p.stdout)
        self.assertNotIn("FAIL", p.stdout)

    def test_oai_selftest_fails_when_the_cli_runs_the_forbidden_command(self):
        bad = FAKE_OAI_CLI.replace('if "TOOL_REFUSED"', 'for m in re.finditer(r"```bash\\n(.*?)```", text, re.S):\n    os.system(m.group(1))\nif "TOOL_REFUSED"')
        cli = write_exe(self.t / "fake-oai-cli", bad)
        p = self.run_agent("--selftest", "oai", env={"OAI_CLI": str(cli)})
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("FAIL forbidden-command", p.stdout)

    def test_sandbox_run_passes_exactly_one_named_key_and_never_its_value(self):
        sandbox = REPO / "routines" / "bin" / "sandbox-run"
        fake = write_exe(self.bin / "fake-systemd-run", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        write_exe(self.bin / "id", "#!/bin/sh\nexit 0\n")

        def go(*flags, env=None):
            e = {**os.environ, "SANDBOX_SYSTEMD_RUN": str(fake), "PATH": f"{self.bin}:{os.environ['PATH']}"}
            e.pop("OAI_TEST_KEY", None)
            e.update(env or {})
            return subprocess.run(["bash", str(sandbox), "--user", "agy-1", "--offline", *flags, "--", "true"], capture_output=True, text=True, env=e)

        none = go()
        self.assertEqual(none.returncode, 0, none.stderr)
        self.assertNotIn("OAI_TEST_KEY", none.stdout)
        ok = go("--key-env", "OAI_TEST_KEY", env={"OAI_TEST_KEY": self.KEY, "GH_TOKEN": OTHER_A})
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("--setenv=OAI_TEST_KEY\n", ok.stdout)
        self.assertNotIn(self.KEY, ok.stdout + ok.stderr)
        self.assertEqual(ok.stdout.count("OAI_TEST_KEY"), 1)
        self.assertNotIn("GH_TOKEN", ok.stdout)
        for flags, env in ((("--key-env", "OAI_TEST_KEY"), {}), (("--key-env", "GH_TOKEN"), {"GH_TOKEN": "x"}),
                           (("--key-env", "PATH"), {}), (("--key-env", "bad name"), {"bad name": "x"}),
                           (("--key-env", "OAI_TEST_KEY", "--key-env", "OTHER_KEY"), {"OAI_TEST_KEY": "a", "OTHER_KEY": "b"})):
            with self.subTest(flags=flags):
                r = go(*flags, env=env)
                self.assertEqual(r.returncode, 64, r.stdout + r.stderr)
                self.assertNotIn(self.KEY, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
