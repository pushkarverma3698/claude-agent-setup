#!/usr/bin/env python3
"""Tests for sandbox-run, sandbox-proxy, setup-agent-users, and agy sandbox configs.

Pure tests run everywhere (no network, no root, no bwrap).
Real bubblewrap tests run where bwrap works and skip explicitly (never silently) elsewhere.

Usage: python3 routines/tests/test_sandbox_run.py
"""
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SANDBOX_RUN = REPO / "routines" / "bin" / "sandbox-run"
SANDBOX_PROXY = REPO / "routines" / "bin" / "sandbox-proxy"
SETUP_AGENT_USERS = REPO / "routines" / "bin" / "setup-agent-users"
AGY_HOSTS = REPO / "lib" / "adapters" / "agy-hosts.json"
AGY_RELEASE = REPO / "lib" / "adapters" / "agy-release.json"
SUDOERS_EXAMPLE = REPO / "examples" / "agent-sandbox.sudoers"

EXPECTED_AGY_HOSTS = [
    "cloudcode-pa.googleapis.com",
    "daily-cloudcode-pa.googleapis.com",
    "oauth2.googleapis.com",
    "www.googleapis.com",
    "accounts.google.com",
    "aicode.googleapis.com",
    "generativelanguage.googleapis.com",
    "antigravity.google",
    "play.googleapis.com",
]


def load_script_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def write_exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "tester"], check=True)
    (path / "hello.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "hello.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    return path


def bwrap_usable():
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False, "bwrap not installed"
    true_bin = "/bin/true" if os.path.exists("/bin/true") else "/usr/bin/true"
    try:
        r = subprocess.run(
            [bwrap, "--unshare-all", "--ro-bind", "/", "/", true_bin],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as e:
        return False, f"bwrap failed to run: {e}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or f"exit {r.returncode}").strip().splitlines()[0]
        return False, f"bwrap unavailable: {detail}"
    return True, "ok"


class ConfigFilesTest(unittest.TestCase):
    def test_agy_hosts_json_exact_list(self):
        data = json.loads(AGY_HOSTS.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertEqual(data.get("hosts"), EXPECTED_AGY_HOSTS)

    def test_agy_release_json_shape(self):
        data = json.loads(AGY_RELEASE.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        for key in ("version", "url", "sha512"):
            self.assertIn(key, data)
        self.assertEqual(data["version"], "1.6.1")

    def test_sudoers_example_restricts_to_sandbox_run_only(self):
        text = SUDOERS_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn("/usr/local/bin/sandbox-run *", text)
        self.assertIn("claude-agent", text)
        self.assertIn("NOPASSWD:", text)
        # agy users must not be granted any sudo rules
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            self.assertFalse(stripped.startswith("agy-"), f"agy user must not have sudo rule: {stripped}")


class SandboxRunPureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sr = load_script_module("sandbox_run_mod", SANDBOX_RUN)

    def test_validate_id(self):
        for good in ("a", "abc-123_XYZ", "wt-" + "a" * 61, "0"):
            self.assertEqual(self.sr.validate_id(good), good)
        for bad in ("", "a" * 65, ".", "..", "../escape", "a/b", "a\\b", "a b", "a;id", "a\x00b"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.sr.validate_id(bad)

    def test_validate_user(self):
        for good in ("agy-1", "agy-2", "agy-42"):
            self.assertEqual(self.sr.validate_user(good), good)
        for bad in ("", "root", "claude-agent", "agy-", "agy-a", "agy-1;id", "../agy-1", "AGY-1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.sr.validate_user(bad)

    def test_validate_command(self):
        self.assertEqual(self.sr.validate_command(["agy", "--version"]), ["agy", "--version"])
        self.assertEqual(
            self.sr.validate_command(["/usr/local/bin/agy", "--no-server", "-p", "hi"]),
            ["/usr/local/bin/agy", "--no-server", "-p", "hi"],
        )
        for bad in (
            [],
            ["bash", "-c", "id"],
            ["/bin/sh"],
            ["python3", "-c", "print(1)"],
            ["sudo", "id"],
            ["/tmp/agy"],
            ["agy", "bad\x00arg"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.sr.validate_command(bad)

    def test_validate_state_and_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            repo = init_git_repo(t / "repo")
            self.assertEqual(self.sr.validate_worktree(str(repo)), repo.resolve())
            with self.assertRaises(ValueError):
                self.sr.validate_worktree(str(t / "missing"))
            non_git = t / "plain"
            non_git.mkdir()
            with self.assertRaises(ValueError):
                self.sr.validate_worktree(str(non_git))
            with self.assertRaises(ValueError):
                self.sr.validate_state("/tmp/../etc")
            with self.assertRaises(ValueError):
                self.sr.validate_state("bad\x00path")
            self.assertEqual(self.sr.validate_state(str(non_git)), non_git.resolve())

    def test_check_agy_guard_enforces_present_and_non_writable(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # Missing hooks.json
            err = self.sr.check_agy_guard(home, check_root_owner=False)
            self.assertIsNotNone(err)

            cfg = home / ".gemini" / "config"
            cfg.mkdir(parents=True)
            hooks = cfg / "hooks.json"

            # Bad JSON
            hooks.write_text("{bad", encoding="utf-8")
            hooks.chmod(0o444)
            self.assertIsNotNone(self.sr.check_agy_guard(home, check_root_owner=False))

            # Missing agy-guard entry
            hooks.chmod(0o644)
            hooks.write_text('{"other": {}}', encoding="utf-8")
            hooks.chmod(0o444)
            self.assertIsNotNone(self.sr.check_agy_guard(home, check_root_owner=False))

            # Valid JSON but world-writable
            hooks.chmod(0o644)
            hooks.write_text('{"agy-guard": {"PreToolUse": []}}', encoding="utf-8")
            hooks.chmod(0o666)
            self.assertIsNotNone(self.sr.check_agy_guard(home, check_root_owner=False))

            # Valid JSON, mode 0644, owned by current non-root user fails when check_root_owner=True
            hooks.chmod(0o644)
            if os.geteuid() != 0:
                self.assertIsNotNone(self.sr.check_agy_guard(home, check_root_owner=True))

            # Valid JSON, mode 0444 (non-writable) passes when check_root_owner=False
            hooks.chmod(0o444)
            self.assertIsNone(self.sr.check_agy_guard(home, check_root_owner=False))

    def test_build_bwrap_argv(self):
        fake_existing = {
            "/usr", "/lib", "/lib64", "/bin",
            "/etc/ssl", "/etc/resolv.conf", "/etc/passwd", "/etc/alternatives", "/etc/hosts",
            "/home/agy-1/.gemini/config/hooks.json",
        }
        fake_links = {"/bin": "usr/bin", "/lib": "usr/lib", "/lib64": "usr/lib64"}
        argv = self.sr.build_bwrap_argv(
            user="agy-1",
            home_dir=Path("/home/agy-1"),
            build_dir=Path("/var/lib/agent-builds/agy-1/wt-1"),
            proxy_sock_host=Path("/tmp/proxy-123/proxy.sock"),
            cmd=["agy", "--version"],
            proxy_port=18080,
            path_exists=lambda p: str(p) in fake_existing,
            is_symlink=lambda p: str(p) in fake_links,
            read_link=lambda p: fake_links[str(p)],
        )
        self.assertEqual(argv[0], "bwrap")
        for req_flag in ("--unshare-all", "--die-with-parent", "--new-session", "--clearenv"):
            self.assertIn(req_flag, argv)

        # Check pairs of flags
        def pairs(flag):
            out = []
            i = 0
            while i < len(argv):
                if argv[i] == flag and i + 2 < len(argv):
                    out.append((argv[i + 1], argv[i + 2]))
                    i += 3
                else:
                    i += 1
            return out

        ro_binds = pairs("--ro-bind")
        binds = pairs("--bind")
        symlinks = pairs("--symlink")
        setenvs = dict(pairs("--setenv"))

        self.assertIn(("/usr", "/usr"), ro_binds)
        self.assertIn(("/etc/ssl", "/etc/ssl"), ro_binds)
        self.assertIn(("/etc/resolv.conf", "/etc/resolv.conf"), ro_binds)
        self.assertIn(("/etc/passwd", "/etc/passwd"), ro_binds)
        self.assertIn(("/etc/alternatives", "/etc/alternatives"), ro_binds)
        self.assertIn(("/home/agy-1/.gemini/config/hooks.json", "/home/agy-1/.gemini/config/hooks.json"), ro_binds)

        self.assertIn(("usr/bin", "/bin"), symlinks)
        self.assertIn(("usr/lib", "/lib"), symlinks)
        self.assertIn(("usr/lib64", "/lib64"), symlinks)

        self.assertIn(("/home/agy-1", "/home/agy-1"), binds)
        self.assertIn(("/var/lib/agent-builds/agy-1/wt-1", "/var/lib/agent-builds/agy-1/wt-1"), binds)
        self.assertIn(("/tmp/proxy-123/proxy.sock", "/tmp/.sandbox-proxy.sock"), binds)

        # Private /tmp, /proc, /dev
        joined = " ".join(argv)
        self.assertIn("--tmpfs /tmp", joined)
        self.assertIn("--proc /proc", joined)
        self.assertIn("--dev /dev", joined)
        self.assertIn("--chdir /var/lib/agent-builds/agy-1/wt-1", joined)

        # Forbidden host paths must never appear in mounts
        for forbidden in ("/run", "/var/run", "/opt", "/etc/claude-routines", "/etc/shadow", "/root", "/home/claude-agent", "/home/agy-2"):
            for src, dst in ro_binds + binds:
                self.assertFalse(src == forbidden or src.startswith(forbidden + "/"), f"forbidden mount {src}")
                self.assertFalse(dst == forbidden or dst.startswith(forbidden + "/"), f"forbidden mount {dst}")

        # Proxy and clean env
        self.assertEqual(setenvs["HOME"], "/home/agy-1")
        self.assertEqual(setenvs["USER"], "agy-1")
        self.assertEqual(setenvs["HTTPS_PROXY"], "http://127.0.0.1:18080")
        self.assertEqual(setenvs["HTTP_PROXY"], "http://127.0.0.1:18080")
        for secret in ("GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY"):
            self.assertNotIn(secret, setenvs)

    def test_wrap_with_limits(self):
        inner = ["bwrap", "--unshare-all", "--", "agy"]
        # When systemd-run works
        cmd_sd = self.sr.wrap_with_limits(inner, has_systemd_user=True, prlimit_bin="/usr/bin/prlimit")
        self.assertEqual(cmd_sd[:3], ["systemd-run", "--user", "--scope"])
        self.assertIn("MemoryMax=2684354560", " ".join(cmd_sd))
        self.assertIn("TasksMax=200", " ".join(cmd_sd))
        # Fallback to prlimit
        cmd_pr = self.sr.wrap_with_limits(inner, has_systemd_user=False, prlimit_bin="/usr/bin/prlimit")
        self.assertEqual(cmd_pr[0], "/usr/bin/prlimit")
        self.assertIn("--data=2684354560", cmd_pr)
        self.assertIn("--nproc=200", cmd_pr)
        self.assertEqual(cmd_pr[-len(inner):], inner)

    def test_slots_limit_refuses_third_with_75(self):
        with tempfile.TemporaryDirectory() as td:
            slots_dir = Path(td)
            fd1 = self.sr.acquire_build_slot(slots_dir, max_slots=2)
            fd2 = self.sr.acquire_build_slot(slots_dir, max_slots=2)
            try:
                self.assertIsNotNone(fd1)
                self.assertIsNotNone(fd2)
                with self.assertRaises(self.sr.ResourceLimitError) as cm:
                    self.sr.acquire_build_slot(slots_dir, max_slots=2)
                self.assertEqual(cm.exception.exit_code, 75)
                self.assertNotIn("\n", str(cm.exception))
            finally:
                os.close(fd1)
                # After releasing slot 1, a new slot can be acquired
                fd3 = self.sr.acquire_build_slot(slots_dir, max_slots=2)
                os.close(fd3)
                os.close(fd2)

    def test_disk_limit_refuses_below_5gb_with_75(self):
        class FakeStatVfs:
            def __init__(self, avail_bytes):
                self.f_frsize = 4096
                self.f_bavail = avail_bytes // 4096

        four_gb = 4 * 1024 * 1024 * 1024
        six_gb = 6 * 1024 * 1024 * 1024
        # Below 5 GB -> ResourceLimitError(75), single line
        with self.assertRaises(self.sr.ResourceLimitError) as cm:
            self.sr.check_free_disk(Path("/var/lib/agent-builds"), statvfs_fn=lambda _: FakeStatVfs(four_gb))
        self.assertEqual(cm.exception.exit_code, 75)
        self.assertNotIn("\n", str(cm.exception))
        # Above 5 GB -> ok
        self.sr.check_free_disk(Path("/var/lib/agent-builds"), statvfs_fn=lambda _: FakeStatVfs(six_gb))

    def test_validate_diff_rejects_unsafe_paths_and_symlinks(self):
        valid_diff = (
            b"diff --git a/src/app.py b/src/app.py\n"
            b"index 1111111..2222222 100644\n"
            b"--- a/src/app.py\n"
            b"+++ b/src/app.py\n"
            b"@@ -1 +1 @@\n"
            b"-old\n"
            b"+new\n"
        )
        self.sr.validate_diff(valid_diff)

        valid_internal_symlink = (
            b"diff --git a/sub/link b/sub/link\n"
            b"new file mode 120000\n"
            b"index 0000000..1111111\n"
            b"--- /dev/null\n"
            b"+++ b/sub/link\n"
            b"@@ -0,0 +1 @@\n"
            b"+../hello.txt\n"
            b"\\ No newline at end of file\n"
        )
        self.sr.validate_diff(valid_internal_symlink)

        bad_cases = {
            "absolute-plus": (
                b"diff --git a/x b/x\n--- /dev/null\n+++ /etc/passwd\n@@ -0,0 +1 @@\n+x\n"
            ),
            "absolute-git-header": (
                b"diff --git a//etc/passwd b//etc/passwd\n--- a//etc/passwd\n+++ b//etc/passwd\n@@ -1 +1 @@\n-a\n+b\n"
            ),
            "dotdot-path": (
                b"diff --git a/../escape.txt b/../escape.txt\n--- /dev/null\n+++ b/../escape.txt\n@@ -0,0 +1 @@\n+x\n"
            ),
            "nested-dotdot": (
                b"diff --git a/a/../../escape.txt b/a/../../escape.txt\n--- /dev/null\n+++ b/a/../../escape.txt\n@@ -0,0 +1 @@\n+x\n"
            ),
            "rename-dotdot": (
                b"diff --git a/ok.txt b/ok.txt\nrename from ok.txt\nrename to ../escape.txt\n"
            ),
            "dotgit-config": (
                b"diff --git a/.git/config b/.git/config\n--- a/.git/config\n+++ b/.git/config\n@@ -1 +1 @@\n-a\n+b\n"
            ),
            "dotgit-hook-case": (
                b"diff --git a/.GIT/hooks/pre-commit b/.GIT/hooks/pre-commit\n--- /dev/null\n+++ b/.GIT/hooks/pre-commit\n@@ -0,0 +1 @@\n+evil\n"
            ),
            "symlink-absolute": (
                b"diff --git a/evil b/evil\nnew file mode 120000\n--- /dev/null\n+++ b/evil\n@@ -0,0 +1 @@\n+/etc/passwd\n"
            ),
            "symlink-escape-dotdot": (
                b"diff --git a/sub/evil b/sub/evil\nnew file mode 120000\n--- /dev/null\n+++ b/sub/evil\n@@ -0,0 +1 @@\n+../../etc/passwd\n"
            ),
            "symlink-existing-modified-escape": (
                b"diff --git a/link b/link\nindex 1111111..2222222 120000\n--- a/link\n+++ b/link\n@@ -1 +1 @@\n-ok\n+/etc/shadow\n"
            ),
            "symlink-into-dotgit": (
                b"diff --git a/link b/link\nnew file mode 120000\n--- /dev/null\n+++ b/link\n@@ -0,0 +1 @@\n+.git/config\n"
            ),
            "symlink-binary-patch": (
                b"diff --git a/link b/link\nnew file mode 120000\nGIT binary patch\nliteral 5\nMcmZQz0000100000\n"
            ),
            "oversize-20mb": b"a" * (20 * 1024 * 1024 + 1),
        }
        for name, payload in bad_cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValueError):
                    self.sr.validate_diff(payload)


class SandboxProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sp = load_script_module("sandbox_proxy_mod", SANDBOX_PROXY)

    def _exchange(self, server, sock_path: Path, use_unix_connect: bool, req: bytes, *, tunnel_payload=None) -> tuple:
        if use_unix_connect:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(5)
                s.connect(str(sock_path))
                s.sendall(req)
                if tunnel_payload is None:
                    chunks = []
                    while True:
                        data = s.recv(4096)
                        if not data:
                            break
                        chunks.append(data)
                    return b"".join(chunks), b""
                hdr = s.recv(4096)
                s.sendall(tunnel_payload)
                reply = s.recv(4096)
                return hdr, reply

        client_sock, server_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        t = threading.Thread(target=server._handle_client, args=(server_sock,), daemon=True)
        t.start()
        try:
            client_sock.settimeout(5)
            client_sock.sendall(req)
            if tunnel_payload is None:
                chunks = []
                while True:
                    data = client_sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                return b"".join(chunks), b""
            hdr = client_sock.recv(4096)
            client_sock.sendall(tunnel_payload)
            reply = client_sock.recv(4096)
            return hdr, reply
        finally:
            client_sock.close()
            t.join(timeout=3)

    def test_proxy_allow_deny_and_private_ip_rejection_with_local_fake(self):
        dns_map = {
            "oauth2.googleapis.com": ["142.250.1.1"],
            "play.googleapis.com": ["127.0.0.1"],  # private/loopback -> must be refused!
            "accounts.google.com": ["10.0.0.5"],  # RFC1918 -> must be refused!
            "www.googleapis.com": ["::1"],  # IPv6 loopback -> must be refused!
            "aicode.googleapis.com": ["142.250.1.2", "192.168.1.1"],  # mixed public+private -> must be refused!
        }

        def fake_resolver(host, port):
            ips = dns_map.get(host, [])
            out = []
            for ip in ips:
                fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
                out.append((fam, socket.SOCK_STREAM, 0, "", (ip, port)))
            return out

        def fake_dialer(ip, port, timeout):
            # Only called AFTER proxy validated allowlist + public IP!
            assert ip == "142.250.1.1" and port == 443
            del timeout
            up_proxy, up_peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

            def echo_once():
                try:
                    up_peer.settimeout(5)
                    data = up_peer.recv(4096)
                    if data:
                        up_peer.sendall(b"ECHO:" + data)
                finally:
                    up_peer.close()

            threading.Thread(target=echo_once, daemon=True).start()
            return up_proxy

        with tempfile.TemporaryDirectory() as td:
            sock_path = Path(td) / "proxy.sock"
            log_buf = io.StringIO()
            server = self.sp.ProxyServer(
                str(sock_path),
                allowed_hosts=set(EXPECTED_AGY_HOSTS),
                log_stream=log_buf,
                resolver=fake_resolver,
                dialer=fake_dialer,
            )
            st = threading.Thread(target=server.serve_forever, daemon=True)
            st.start()
            server.ready.wait(timeout=5)
            try:
                # Socket created with 0600 permissions
                self.assertTrue(sock_path.exists())
                self.assertEqual(stat.S_IMODE(sock_path.stat().st_mode), 0o600)

                use_unix_connect = True
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.settimeout(2)
                    probe.connect(str(sock_path))
                except PermissionError:
                    use_unix_connect = False
                finally:
                    probe.close()

                # 1. Denied host
                resp, _ = self._exchange(
                    server, sock_path, use_unix_connect,
                    b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\nProxy-Authorization: secret-tok\r\n\r\n",
                )
                self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), resp)

                # 2. Allowed host, wrong port
                resp, _ = self._exchange(
                    server, sock_path, use_unix_connect,
                    b"CONNECT oauth2.googleapis.com:80 HTTP/1.1\r\n\r\n",
                )
                self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), resp)

                # 3. Non-CONNECT method (GET with secret path/query)
                resp, _ = self._exchange(
                    server, sock_path, use_unix_connect,
                    b"GET http://oauth2.googleapis.com/v1/secret?token=SUPERSECRET HTTP/1.1\r\n\r\n",
                )
                self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), resp)

                # 4. Subdomain / suffix / prefix bypasses
                for bad_host in (
                    "evil-oauth2.googleapis.com:443",
                    "oauth2.googleapis.com.evil.com:443",
                    "sub.oauth2.googleapis.com:443",
                    "127.0.0.1:443",
                ):
                    resp, _ = self._exchange(
                        server, sock_path, use_unix_connect,
                        f"CONNECT {bad_host} HTTP/1.1\r\n\r\n".encode(),
                    )
                    self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), (bad_host, resp))

                # 5. Allowed hostnames that resolve to private/loopback IPs -> 403!
                for priv_host in (
                    "play.googleapis.com",
                    "accounts.google.com",
                    "www.googleapis.com",
                    "aicode.googleapis.com",
                ):
                    resp, _ = self._exchange(
                        server, sock_path, use_unix_connect,
                        f"CONNECT {priv_host}:443 HTTP/1.1\r\n\r\n".encode(),
                    )
                    self.assertTrue(resp.startswith(b"HTTP/1.1 403 "), (priv_host, resp))

                # 6. Allowed host resolving to public IP -> 200 and full tunnel works!
                hdr, reply = self._exchange(
                    server, sock_path, use_unix_connect,
                    b"CONNECT oauth2.googleapis.com:443 HTTP/1.1\r\nHost: oauth2.googleapis.com:443\r\n\r\n",
                    tunnel_payload=b"ping-through-proxy",
                )
                self.assertTrue(hdr.startswith(b"HTTP/1.1 200 "), hdr)
                self.assertEqual(reply, b"ECHO:ping-through-proxy")

                # 7. Log contains host only, never tokens/paths/headers
                logs = log_buf.getvalue()
                self.assertIn("example.com", logs)
                self.assertIn("oauth2.googleapis.com", logs)
                self.assertNotIn("secret-tok", logs)
                self.assertNotIn("SUPERSECRET", logs)
                self.assertNotIn("/v1/secret", logs)
            finally:
                server.shutdown()
                st.join(timeout=3)
            self.assertFalse(sock_path.exists())


class PushPullDropFlowTest(unittest.TestCase):
    def test_push_pull_drop_end_to_end_with_fake_sudo(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            wt = init_git_repo(t / "worktree")
            # Add uncommitted change and untracked file; also a gitignored secret
            (wt / ".gitignore").write_text(".env\n", encoding="utf-8")
            (wt / ".env").write_text("SECRET=do-not-copy\n", encoding="utf-8")
            (wt / "hello.txt").write_text("hello modified\n", encoding="utf-8")
            (wt / "untracked.txt").write_text("new uncommitted\n", encoding="utf-8")

            builds = t / "builds"
            user_builds = builds / "agy-1"
            user_builds.mkdir(parents=True)
            fake_bin = t / "bin"
            fake_bin.mkdir()
            # Fake sudo strips `-n -u <user>` and invokes the command locally with fake user
            write_exe(
                fake_bin / "sudo",
                textwrap.dedent(f"""\
                    #!/usr/bin/env python3
                    import os, subprocess, sys
                    args = sys.argv[1:]
                    user = "agy-1"
                    i = 0
                    while i < len(args):
                        if args[i] == "-n":
                            i += 1
                        elif args[i] == "-u" and i + 1 < len(args):
                            user = args[i + 1]
                            i += 2
                        else:
                            break
                    env = dict(os.environ)
                    env["SANDBOX_FAKE_USER"] = user
                    env["SANDBOX_BUILDS_DIR"] = {str(builds)!r}
                    env["SANDBOX_DIFF_NO_BWRAP"] = "1"
                    sys.exit(subprocess.call(args[i:], env=env))
                """),
            )
            env = dict(os.environ)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            env["SANDBOX_BUILDS_DIR"] = str(builds)

            # 1. Push worktree -> fresh 1-commit git repo in build folder
            p = subprocess.run(
                [sys.executable, str(SANDBOX_RUN), "push", "--worktree", str(wt), "--id", "run-1", "--user", "agy-1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            bdir = user_builds / "run-1"
            self.assertTrue((bdir / "hello.txt").is_file())
            self.assertEqual((bdir / "hello.txt").read_text(), "hello modified\n")
            self.assertEqual((bdir / "untracked.txt").read_text(), "new uncommitted\n")
            self.assertFalse((bdir / ".env").exists(), "gitignored .env must not be pushed")
            # Fresh 1-commit git repo, no remotes
            cnt = subprocess.run(["git", "-C", str(bdir), "rev-list", "--count", "HEAD"], capture_output=True, text=True, check=True)
            self.assertEqual(cnt.stdout.strip(), "1")
            remotes = subprocess.run(["git", "-C", str(bdir), "remote"], capture_output=True, text=True, check=True)
            self.assertEqual(remotes.stdout.strip(), "")

            # 2. Simulate agent edits in build folder (modify, add new file, binary file, delete)
            (bdir / "hello.txt").write_text("agent edited\n", encoding="utf-8")
            (bdir / "added.py").write_text("print('hi')\n", encoding="utf-8")
            (bdir / "bin.dat").write_bytes(b"\x00\x01\x02\xffbinary")
            (bdir / "untracked.txt").unlink()

            # 3. Pull changes back into real worktree
            p2 = subprocess.run(
                [sys.executable, str(SANDBOX_RUN), "pull", "--worktree", str(wt), "--id", "run-1", "--user", "agy-1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
            self.assertEqual((wt / "hello.txt").read_text(), "agent edited\n")
            self.assertEqual((wt / "added.py").read_text(), "print('hi')\n")
            self.assertEqual((wt / "bin.dat").read_bytes(), b"\x00\x01\x02\xffbinary")
            self.assertFalse((wt / "untracked.txt").exists())

            # 4. Drop removes only that build folder
            (user_builds / "keep-other").mkdir()
            p3 = subprocess.run(
                [sys.executable, str(SANDBOX_RUN), "drop", "--id", "run-1", "--user", "agy-1"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p3.returncode, 0, p3.stderr + p3.stdout)
            self.assertFalse(bdir.exists())
            self.assertTrue((user_builds / "keep-other").exists())


class SetupAgentUsersTest(unittest.TestCase):
    def _make_agy_tarball(self, dest: Path, version_text: str) -> str:
        with tempfile.TemporaryDirectory() as td:
            agy = Path(td) / "agy"
            agy.write_text(f"#!/bin/sh\necho 'agy {version_text}'\n", encoding="utf-8")
            agy.chmod(0o755)
            with tarfile.open(dest, "w:gz") as tf:
                tf.add(agy, arcname="agy")
        return hashlib.sha512(dest.read_bytes()).hexdigest()

    def _setup_fake_env(self, t: Path, accounts_output="g1\ng2\n", groups_map=None, visudo_rc=0):
        root = t / "root"
        (root / "home").mkdir(parents=True)
        (root / "usr" / "local" / "bin").mkdir(parents=True)
        (root / "usr" / "local" / "lib" / "claude-routines").mkdir(parents=True)
        (root / "etc" / "sudoers.d").mkdir(parents=True)
        fbin = t / "fbin"
        fbin.mkdir()
        groups_map = groups_map or {}
        state_file = t / "users.json"
        state_file.write_text(json.dumps(groups_map), encoding="utf-8")

        write_exe(fbin / "agent-accounts", f"#!/bin/sh\ncat <<'EOF'\n{accounts_output}EOF\n")
        write_exe(
            fbin / "visudo",
            f"#!/bin/sh\nexit {visudo_rc}\n",
        )
        write_exe(
            fbin / "useradd",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, os, pathlib, sys
                user = sys.argv[-1]
                st = json.loads(pathlib.Path({str(state_file)!r}).read_text())
                st.setdefault(user, [user])
                pathlib.Path({str(state_file)!r}).write_text(json.dumps(st))
                home = pathlib.Path({str(root / "home")!r}) / user
                home.mkdir(parents=True, exist_ok=True)
            """),
        )
        write_exe(fbin / "passwd", "#!/bin/sh\nexit 0\n")
        write_exe(
            fbin / "id",
            textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, pathlib, sys
                args = sys.argv[1:]
                st = json.loads(pathlib.Path({str(state_file)!r}).read_text())
                user = args[-1]
                if user not in st:
                    sys.exit(1)
                if "-nG" in args:
                    print(" ".join(st[user]))
                else:
                    print(user)
            """),
        )
        env = dict(os.environ)
        env["PATH"] = f"{fbin}:{env.get('PATH', '')}"
        env["AGENT_ACCOUNTS_BIN"] = str(fbin / "agent-accounts")
        env["SETUP_AGENT_USERS_FAKE_ROOT"] = "1"
        return root, env

    def test_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            root, env = self._setup_fake_env(t, accounts_output="g1\ng2\n")
            tar_path = t / "agy.tgz"
            sha = self._make_agy_tarball(tar_path, "1.6.1")
            rel = t / "agy-release.json"
            rel.write_text(json.dumps({"version": "1.6.1", "url": tar_path.as_uri(), "sha512": sha}))

            p = subprocess.run(
                [
                    sys.executable,
                    str(SETUP_AGENT_USERS),
                    "--dry-run",
                    "--root", str(root),
                    "--release-file", str(rel),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            self.assertIn("dry-run", p.stdout.lower())
            self.assertFalse((root / "var" / "lib" / "agent-builds").exists())
            self.assertFalse((root / "etc" / "sudoers.d" / "agent-sandbox").exists())
            self.assertFalse((root / "usr" / "local" / "bin" / "agy").exists())
            self.assertFalse((root / "home" / "agy-1").exists())

    def test_refuses_forbidden_groups(self):
        for bad_group in ("docker", "sudo", "adm", "claude-agent"):
            with self.subTest(bad_group=bad_group):
                with tempfile.TemporaryDirectory() as td:
                    t = Path(td)
                    root, env = self._setup_fake_env(
                        t,
                        accounts_output="g1\n",
                        groups_map={"agy-1": ["agy-1", bad_group]},
                    )
                    p = subprocess.run(
                        [sys.executable, str(SETUP_AGENT_USERS), "--root", str(root)],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn("agy-1", p.stderr)
                    self.assertIn(bad_group, p.stderr)
                    self.assertFalse((root / "var" / "lib" / "agent-builds").exists())

    def test_wrong_checksum_installs_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            root, env = self._setup_fake_env(t, accounts_output="g1\n")
            tar_path = t / "agy.tgz"
            self._make_agy_tarball(tar_path, "1.6.1")
            rel = t / "agy-release.json"
            rel.write_text(json.dumps({"version": "1.6.1", "url": tar_path.as_uri(), "sha512": "0" * 128}))

            p = subprocess.run(
                [
                    sys.executable,
                    str(SETUP_AGENT_USERS),
                    "--root", str(root),
                    "--release-file", str(rel),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("sha512", p.stderr.lower())
            self.assertFalse((root / "usr" / "local" / "bin" / "agy").exists())

    def test_valid_install_and_idempotency_preserves_existing_signin(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            root, env = self._setup_fake_env(
                t,
                accounts_output="g1\ng2\n",
                groups_map={"agy-1": ["agy-1"]},  # agy-1 already exists!
            )
            # Pre-existing agy-1 home with sign-in credentials
            existing_cred = root / "home" / "agy-1" / ".gemini" / "oauth_creds.json"
            existing_cred.parent.mkdir(parents=True)
            existing_cred.write_text('{"keep":"signin"}\n', encoding="utf-8")

            tar_path = t / "agy.tgz"
            sha = self._make_agy_tarball(tar_path, "1.6.1")
            rel = t / "agy-release.json"
            rel.write_text(json.dumps({"version": "1.6.1", "url": tar_path.as_uri(), "sha512": sha}))

            p = subprocess.run(
                [
                    sys.executable,
                    str(SETUP_AGENT_USERS),
                    "--root", str(root),
                    "--release-file", str(rel),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)

            # Existing sign-in preserved!
            self.assertEqual(existing_cred.read_text(), '{"keep":"signin"}\n')
            # Homes 0700
            for u in ("agy-1", "agy-2"):
                self.assertEqual(stat.S_IMODE((root / "home" / u).stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE((root / "var" / "lib" / "agent-builds" / u).stat().st_mode), 0o700)
                hooks_json = root / "home" / u / ".gemini" / "config" / "hooks.json"
                self.assertTrue(hooks_json.is_file())
                self.assertEqual(stat.S_IMODE(hooks_json.stat().st_mode), 0o644)
                hdata = json.loads(hooks_json.read_text())
                self.assertIn("agy-guard", hdata)
            # /var/lib/agent-builds 0711
            self.assertEqual(stat.S_IMODE((root / "var" / "lib" / "agent-builds").stat().st_mode), 0o711)
            # Slots created
            self.assertTrue((root / "var" / "lib" / "agent-builds" / ".slots" / "slot-1").is_file())
            self.assertTrue((root / "var" / "lib" / "agent-builds" / ".slots" / "slot-2").is_file())
            # Guard hooks installed
            hdir = root / "usr" / "local" / "lib" / "claude-routines" / "agy-hooks"
            for exe in ("agy-guard", "guard-bash.sh", "token-guard.py"):
                self.assertTrue((hdir / exe).is_file())
                self.assertEqual(stat.S_IMODE((hdir / exe).stat().st_mode), 0o755)
            self.assertTrue((hdir / "agy-guard.json").is_file())
            self.assertTrue((hdir / "token_guard" / "__init__.py").is_file())
            # Sudoers installed 0440
            sudoers_dst = root / "etc" / "sudoers.d" / "agent-sandbox"
            self.assertTrue(sudoers_dst.is_file())
            self.assertEqual(stat.S_IMODE(sudoers_dst.stat().st_mode), 0o440)
            self.assertIn("agy-1, agy-2", sudoers_dst.read_text())
            # agy installed 0755
            agy_dst = root / "usr" / "local" / "bin" / "agy"
            self.assertTrue(agy_dst.is_file())
            self.assertEqual(stat.S_IMODE(agy_dst.stat().st_mode), 0o755)

            # Second run with empty url/sha512 succeeds idempotently because agy 1.6.1 is already installed!
            rel_empty = t / "agy-release-empty.json"
            rel_empty.write_text(json.dumps({"version": "1.6.1", "url": "", "sha512": ""}))
            p2 = subprocess.run(
                [
                    sys.executable,
                    str(SETUP_AGENT_USERS),
                    "--root", str(root),
                    "--release-file", str(rel_empty),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
            self.assertEqual(existing_cred.read_text(), '{"keep":"signin"}\n')

    def test_failed_visudo_installs_no_sudoers(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            root, env = self._setup_fake_env(t, accounts_output="g1\n", visudo_rc=1)
            tar_path = t / "agy.tgz"
            sha = self._make_agy_tarball(tar_path, "1.6.1")
            rel = t / "agy-release.json"
            rel.write_text(json.dumps({"version": "1.6.1", "url": tar_path.as_uri(), "sha512": sha}))
            p = subprocess.run(
                [sys.executable, str(SETUP_AGENT_USERS), "--root", str(root), "--release-file", str(rel)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse((root / "etc" / "sudoers.d" / "agent-sandbox").exists())


class RealBwrapSandboxTest(unittest.TestCase):
    def test_real_bwrap_selftest_and_isolation(self):
        ok, reason = bwrap_usable()
        if not ok:
            print(f"SKIP real-bwrap-sandbox: {reason}", flush=True)
            self.skipTest(f"real bwrap sandbox skipped: {reason}")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            builds = t / "builds"
            home = t / "home"
            builds.mkdir(mode=0o711)
            home.mkdir(mode=0o700)
            env = dict(os.environ)
            env["HOME"] = str(home)
            env["SANDBOX_BUILDS_DIR"] = str(builds)
            env["SANDBOX_SLOTS_DIR"] = str(builds / ".slots")
            p = subprocess.run(
                [sys.executable, str(SANDBOX_RUN), "--selftest"],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            print(p.stdout, end="", flush=True)
            if p.stderr:
                print(p.stderr, end="", file=sys.stderr, flush=True)
            self.assertEqual(p.returncode, 0, f"sandbox-run --selftest failed:\n{p.stdout}\n{p.stderr}")
            lines = [l for l in p.stdout.splitlines() if l.startswith(("PASS ", "FAIL "))]
            self.assertEqual(len(lines), 13, f"expected 13 PASS/FAIL lines, got:\n{p.stdout}")
            self.assertTrue(all(l.startswith("PASS ") for l in lines), p.stdout)


if __name__ == "__main__":
    unittest.main()
