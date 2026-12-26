#!/usr/bin/env python3
"""Tests for lib/adapters/deepseek.py and agent-run --harness deepseek (local HTTPServer, zero network)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
from adapters import deepseek as ds_adapter  # noqa: E402


class FakeDeepSeekHandler(BaseHTTPRequestHandler):
    responses = {}

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        key = auth.replace("Bearer ", "").strip()
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        code, payload = FakeDeepSeekHandler.responses.get(key, (401, {"error": {"message": f"bad key {key}"}}))
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), FakeDeepSeekHandler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}/v1"
        self.tmp = Path(tempfile.mkdtemp(prefix="ds-test-"))
        self.keydir = self.tmp / "keys"
        self.keydir.mkdir()
        FakeDeepSeekHandler.responses = {}

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_happy_path_and_token_counts(self):
        key = "sk-deepseek-GOODKEY123"
        (self.keydir / "deepseek-1").write_text(key + "\n")
        FakeDeepSeekHandler.responses[key] = (
            200,
            {
                "id": "chatcmpl-1",
                "choices": [{"message": {"content": "all fixed"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45, "prompt_cache_hit_tokens": 30},
            },
        )
        res = ds_adapter.run(
            "builder",
            "deepseek-chat",
            None,
            self.tmp,
            "fix it",
            env={"DEEPSEEK_API_BASE": self.base},
            account="deepseek-1",
            key_dir=self.keydir,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["text"], "all fixed")
        self.assertEqual(res["tokens"], {"in": 120, "out": 45, "cached": 30})
        self.assertEqual(res["session_id"], "chatcmpl-1")

    def test_auth_error_scrubs_api_key(self):
        key = "sk-deepseek-SECRET999"
        (self.keydir / "deepseek-1").write_text(key + "\n")
        res = ds_adapter.run(
            "builder",
            "deepseek-chat",
            None,
            self.tmp,
            "hi",
            env={"DEEPSEEK_API_BASE": self.base},
            account="deepseek-1",
            key_dir=self.keydir,
        )
        self.assertEqual(res["status"], "auth")
        self.assertNotIn(key, res.get("error") or "")

    def test_agent_run_falls_back_across_deepseek_accounts(self):
        k1, k2 = "sk-deepseek-LIMIT1", "sk-deepseek-OK2"
        (self.keydir / "deepseek-1").write_text(k1 + "\n")
        (self.keydir / "deepseek-2").write_text(k2 + "\n")
        FakeDeepSeekHandler.responses[k1] = (429, {"error": {"message": "rate limit exceeded"}})
        FakeDeepSeekHandler.responses[k2] = (
            200,
            {"id": "chatcmpl-2", "choices": [{"message": {"content": "backup worked"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}},
        )
        brief = self.tmp / "brief.md"
        brief.write_text("hello")
        env = dict(
            os.environ,
            DEEPSEEK_API_BASE=self.base,
            CLAUDE_LOGIN_KEYDIR=str(self.keydir),
            CLAUDE_PROFILES="deepseek-1:deepseek deepseek-2:deepseek",
        )
        r = subprocess.run(
            [
                sys.executable,
                str(ROOT / "routines/bin/agent-run"),
                "--role",
                "builder",
                "--harness",
                "deepseek",
                "--model",
                "deepseek-chat",
                "--dir",
                str(self.tmp),
                "--brief",
                str(brief),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["account"], "deepseek-2")
        self.assertEqual(out["text"], "backup worked")


if __name__ == "__main__":
    unittest.main(verbosity=1)
