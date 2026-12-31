#!/usr/bin/env python3
"""Tests for routines/bin/brain-context (read-only stdio MCP client, fail-open)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "routines/bin/brain-context"

FAKE_MCP = r'''#!/usr/bin/env python3
import json, os, sys, time
log = os.environ.get("FAKE_MCP_LOG")
import threading
def _late(msg, delay):
    time.sleep(delay)
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(req) + "\n")
    if req.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2024-11-05"}}) + "\n")
        sys.stdout.flush()
    elif req.get("method") == "tools/call":
        sleep_s = float(os.environ.get("FAKE_MCP_SLEEP") or 0)
        if sleep_s > 0:
            time.sleep(sleep_s)
        args = req["params"]["arguments"]
        if os.environ.get("FAKE_MCP_RPC_ERROR"):
            msg = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32000, "message": "server down"}}
        elif os.environ.get("FAKE_MCP_ERROR"):
            msg = {"jsonrpc": "2.0", "id": req["id"], "result": {"isError": True, "content": [{"type": "text", "text": "boom"}]}}
        elif os.environ.get("FAKE_MCP_EMPTY"):
            msg = {"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": "No memories found for query."}]}}
        elif os.environ.get("FAKE_MCP_BLOCKS"):
            n = int(os.environ["FAKE_MCP_BLOCKS"])
            body = "\n\n".join(
                f"--- Result {i} ---\ndecision 2026-12-2{i % 9}\nMemory block {i} for {args['project']}: {args['query']}"
                for i in range(1, n + 1)
            )
            msg = {"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": body}]}}
        elif os.environ.get("FAKE_MCP_COUNT"):
            n = int(os.environ["FAKE_MCP_COUNT"])
            msg = {"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": f"Memory {i} for {args['project']}: {args['query']}"} for i in range(1, n + 1)]}}
        else:
            text = f"Result for {args['project']}: {args['query']} (limit={args['limit']})"
            msg = {"jsonrpc": "2.0", "id": req["id"], "result": {"content": [{"type": "text", "text": text}]}}
        if os.environ.get("FAKE_MCP_EXIT_ON_EOF"):
            threading.Thread(target=_late, args=(msg, 0.5), daemon=True).start()
            continue
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()
if os.environ.get("FAKE_MCP_EXIT_ON_EOF"):
    os._exit(0)  # like the real hub: stdin EOF ends it before an async reply
'''


class BrainContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="bc-test-")
        self.addCleanup(self.tmp_dir.cleanup)
        self.tmp = Path(self.tmp_dir.name)
        self.fake = self.tmp / "fake-mcp"
        self.fake.write_text(FAKE_MCP, encoding="utf-8")
        os.chmod(self.fake, 0o755)

    def _run(self, *extra_args, extra_env=None, timeout=10):
        env = dict(os.environ)
        env["BRAIN_MCP_CMD"] = f"{sys.executable} {self.fake}"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(BIN), "--project", "agent-setup", "--query", "telegram login", *extra_args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def test_waits_for_reply_when_server_exits_on_stdin_eof(self):
        r = self._run(extra_env={"FAKE_MCP_EXIT_ON_EOF": "1"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("Result for agent-setup", r.stdout)

    def test_happy_path_and_read_only_tool(self):
        log = self.tmp / "mcp.jsonl"
        r = self._run("--limit", "5", extra_env={"FAKE_MCP_LOG": str(log)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Result for agent-setup: telegram login (limit=5)", r.stdout)
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
        tool_calls = [c["params"]["name"] for c in calls if c.get("method") == "tools/call"]
        self.assertEqual(tool_calls, ["search_memory"])

    def test_caps_multi_content_items_at_limit(self):
        r = self._run("--limit", "5", extra_env={"FAKE_MCP_COUNT": "8"})
        self.assertEqual(r.returncode, 0, r.stderr)
        for i in range(1, 6):
            self.assertIn(f"Memory {i} for agent-setup: telegram login", r.stdout)
        for i in range(6, 9):
            self.assertNotIn(f"Memory {i} for agent-setup", r.stdout)

    def test_caps_result_blocks_in_single_text_item_at_limit(self):
        r = self._run("--limit", "5", extra_env={"FAKE_MCP_BLOCKS": "8"})
        self.assertEqual(r.returncode, 0, r.stderr)
        for i in range(1, 6):
            self.assertIn(f"Memory block {i} for agent-setup: telegram login", r.stdout)
        for i in range(6, 9):
            self.assertNotIn(f"Memory block {i} for agent-setup", r.stdout)

    def test_no_memories_found_outputs_nothing(self):
        r = self._run(extra_env={"FAKE_MCP_EMPTY": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")

    def test_fail_open_on_error_missing_cmd_or_bad_cmd(self):
        for label, extra in (
            ("isError", {"FAKE_MCP_ERROR": "1"}),
            ("rpc-error", {"FAKE_MCP_RPC_ERROR": "1"}),
            ("missing-bin", {"BRAIN_MCP_CMD": "/nonexistent/binary"}),
            ("bad-quotes", {"BRAIN_MCP_CMD": "'unterminated"}),
        ):
            with self.subTest(case=label):
                r = self._run(extra_env=extra)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, "")

    def test_fail_open_on_timeout(self):
        t0 = time.monotonic()
        r = self._run("--timeout", "0.5", extra_env={"FAKE_MCP_SLEEP": "5"}, timeout=5)
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertLess(elapsed, 4.0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
