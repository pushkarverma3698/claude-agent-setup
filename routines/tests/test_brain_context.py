#!/usr/bin/env python3
"""Tests for routines/bin/brain-context (stdio MCP client, fail-open)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "routines/bin/brain-context"

FAKE_MCP = r'''#!/usr/bin/env python3
import json, os, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2024-11-05"}}) + "\n")
        sys.stdout.flush()
    elif req.get("method") == "tools/call":
        args = req["params"]["arguments"]
        if os.environ.get("FAKE_MCP_ERROR"):
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"isError": True, "content": [{"type": "text", "text": "boom"}]}}) + "\n")
        else:
            text = f"Result for {args['project']}: {args['query']} (limit={args['limit']})"
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": text}]}}) + "\n")
        sys.stdout.flush()
'''


class BrainContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bc-test-"))
        self.fake = self.tmp / "fake-mcp"
        self.fake.write_text(FAKE_MCP, encoding="utf-8")
        os.chmod(self.fake, 0o755)

    def test_happy_path(self):
        env = dict(os.environ, BRAIN_MCP_CMD=f"{sys.executable} {self.fake}")
        r = subprocess.run(
            [sys.executable, str(BIN), "--project", "agent-setup", "--query", "telegram login", "--limit", "5"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Result for agent-setup: telegram login (limit=5)", r.stdout)

    def test_fail_open_on_error_or_missing_cmd(self):
        env = dict(os.environ, BRAIN_MCP_CMD=f"{sys.executable} {self.fake}", FAKE_MCP_ERROR="1")
        r = subprocess.run(
            [sys.executable, str(BIN), "--project", "agent-setup", "--query", "x"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

        env2 = dict(os.environ, BRAIN_MCP_CMD="/nonexistent/binary")
        r2 = subprocess.run(
            [sys.executable, str(BIN), "--project", "agent-setup", "--query", "x"],
            env=env2,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(r2.stdout, "")


if __name__ == "__main__":
    unittest.main(verbosity=1)
