#!/usr/bin/env python3
"""T-271: the Claude adapter finds claude by absolute path when the account's PATH lacks it, and a missing binary is a
config block ("config"), not a build error; build-dispatch refuses to start a build when the runner is missing.
No network, no real models. Usage: python3 routines/tests/test_claude_resolve.py"""
import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "lib"))
from adapters import claude as claude_adapter  # noqa: E402
from adapters import resolve_binary  # noqa: E402

FAKE = '#!/bin/bash\ncat >/dev/null\necho \'{"type":"result","result":"done","session_id":"s1","usage":{"input_tokens":1,"output_tokens":1}}\'\n'


def fake_claude(path: Path) -> Path:
    path.write_text(FAKE)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        (self.t / "work").mkdir()

    def test_empty_path_and_configured_absolute_path_resolves(self):
        exe = fake_claude(self.t / "claude")
        env = {"PATH": "", "HOME": str(self.t), "CLAUDE_BIN": str(exe)}
        self.assertEqual(resolve_binary("claude", env), str(exe))
        res = claude_adapter.run("builder", "m", None, self.t / "work", "brief", env=env)
        self.assertEqual(res["status"], "ok", res)

    def test_home_local_bin_found_when_path_lacks_it(self):
        (self.t / ".local" / "bin").mkdir(parents=True)
        exe = fake_claude(self.t / ".local" / "bin" / "claude")
        self.assertEqual(resolve_binary("claude", {"PATH": "", "HOME": str(self.t)}), str(exe))

    def test_missing_binary_is_config_not_error(self):
        env = {"PATH": "", "HOME": str(self.t), "CLAUDE_BIN": str(self.t / "nope")}
        res = claude_adapter.run("builder", "m", None, self.t / "work", "brief", env=env)
        self.assertEqual(res["status"], "config", res)
        self.assertIn("claude", res["error"])
        self.assertNotIn("not found on PATH", res["error"])


class AccountModeTests(unittest.TestCase):
    def test_claude_bin_is_the_one_that_runs_in_account_mode(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            exe = fake_claude(d / "claude")
            prof = d / "profile-env"   # like claude-profile-env: hardcodes a path that does not exist
            prof.write_text('claude=/nonexistent/claude\n')
            (d / "work").mkdir()
            env = {"PATH": "/usr/bin:/bin", "HOME": str(d), "CLAUDE_BIN": str(exe)}
            res = claude_adapter.run("builder", "m", None, d / "work", "brief", env=env, account="alt", profile_env=prof)
            self.assertEqual(res["status"], "ok", res)


    def test_account_mode_with_no_runnable_claude_is_config(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            prof = d / "profile-env"
            prof.write_text('claude=/nonexistent/claude\n')
            (d / "work").mkdir()
            env = {"PATH": "/usr/bin:/bin", "HOME": str(d)}
            res = claude_adapter.run("builder", "m", None, d / "work", "brief", env=env, account="alt", profile_env=prof)
            self.assertEqual(res["status"], "config", res)


class DispatchTests(unittest.TestCase):
    def test_runner_missing_names_the_binary(self):
        loader = importlib.machinery.SourceFileLoader("build_dispatch", str(REPO / "routines" / "bin" / "build-dispatch"))
        spec = importlib.util.spec_from_loader("build_dispatch", loader)
        bd = importlib.util.module_from_spec(spec)
        loader.exec_module(bd)
        with tempfile.TemporaryDirectory() as d:
            old = dict(os.environ)
            try:
                os.environ["CLAUDE_BIN"] = os.path.join(d, "nope")
                self.assertIn("claude binary not found", bd.runner_missing("claude"))
                os.environ["CLAUDE_BIN"] = str(fake_claude(Path(d) / "claude"))
                self.assertEqual(bd.runner_missing("claude"), "")
            finally:
                os.environ.clear()
                os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
