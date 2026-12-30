#!/usr/bin/env python3
"""Tests for routines/bin/agent-quota and routines/bin/build-dispatch (T-225, T-226).

Uses fake commands only. No network, no sudo, no tokens, no private names.
Usage: python3 routines/tests/test_build_dispatch.py
"""
import datetime
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
REPO = BIN.parent.parent
AGENT_QUOTA = BIN / "agent-quota"
BUILD_DISPATCH = BIN / "build-dispatch"
ROUTINE_DISPATCH = BIN / "routine-dispatch"
ROUTINE_SWITCH = BIN / "routine-switch"
RUNS = BIN / "runs"


def iso_at(dt_obj):
    return dt_obj.strftime("%Y-%m-%dT%H:%M:%SZ")


class AgentQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        self.fake_cmd = t / "fake-agy-usage"
        self.fake_cmd.write_text(
            "#!/bin/bash\n"
            'u="${1:-$AGENT_QUOTA_USER}"\n'
            'echo "$u" >> "$FAKE_DIR/calls.log"\n'
            'rc=$(cat "$FAKE_DIR/$u.rc" 2>/dev/null || echo 0)\n'
            'cat "$FAKE_DIR/$u.out" 2>/dev/null || true\n'
            '[ -f "$FAKE_DIR/$u.err" ] && cat "$FAKE_DIR/$u.err" >&2 || true\n'
            'exit "$rc"\n'
        )
        self.fake_cmd.chmod(0o755)
        (t / "home").mkdir()
        self.env = dict(
            {k: v for k, v in os.environ.items() if k != "AGENT_QUOTA_TTL"},
            HOME=str(t / "home"),
            FAKE_DIR=str(t),
            AGENT_QUOTA_CMD=str(self.fake_cmd),
            AGENT_QUOTA_CACHE_DIR=str(t / "cache"),
            AGENT_QUOTA_NOW="2026-12-20T10:00:00Z",
        )

    def run_quota(self, *args, env_extra=None):
        env = dict(self.env, **(env_extra or {}))
        return subprocess.run([sys.executable, str(AGENT_QUOTA), *args], env=env, capture_output=True, text=True)

    def set_out(self, user, out, rc=0, err=""):
        (self.t / f"{user}.out").write_text(out)
        (self.t / f"{user}.rc").write_text(str(rc))
        if err:
            (self.t / f"{user}.err").write_text(err)

    def calls(self):
        p = self.t / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    GROUPS = (
        "Gemini Models\tWeekly Limit Remaining\t0%\t2026-12-25T00:00:00Z\n"
        "Gemini Models\tFive Hour Limit Remaining\tdisabled\n"
        "Claude and GPT models\tWeekly Limit Remaining\t30%\t2026-12-26T00:00:00Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t99%\t2026-12-20T15:00:00Z\n"
    )

    def test_reports_each_model_group_and_disabled_is_zero(self):
        self.set_out("g1", self.GROUPS)
        p = self.run_quota("--user", "g1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        d = json.loads(p.stdout)
        self.assertEqual((d["weekly"], d["five_hour"]), (0, 0), d)   # top level stays Gemini, never Claude's 99%
        self.assertEqual((d["groups"]["gemini"]["weekly"], d["groups"]["gemini"]["five_hour"]), (0, 0))
        self.assertEqual((d["groups"]["claude"]["weekly"], d["groups"]["claude"]["five_hour"]), (30, 99))
        text = self.run_quota("--user", "g1").stdout
        self.assertIn("claude weekly=30% five_hour=99%", text)

    def test_parses_tab_lines_and_caches_10_minutes_per_user(self):
        self.set_out(
            "g1",
            "Gemini Models\tWeekly Limit Remaining\t76%\t2026-12-25T13:38:03Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t100%\t2026-12-20T15:00:00Z\n",
        )
        self.set_out(
            "g2",
            "Gemini Models\tWeekly Limit Remaining\t42%\t2026-12-26T00:00:00Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t8%\t2026-12-20T12:30:00Z\n",
        )
        p = self.run_quota("--user", "g1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        d = json.loads(p.stdout)
        self.assertEqual(d["state"], "ok")
        self.assertEqual(d["weekly"], 76)
        self.assertEqual(d["five_hour"], 100)
        self.assertEqual(d["weekly_reset"], "2026-12-25T13:38:03Z")
        self.assertEqual(d["five_hour_reset"], "2026-12-20T15:00:00Z")

        # Within 10 minutes: cached, no second call
        p2 = self.run_quota("--user", "g1", "--json", env_extra={"AGENT_QUOTA_NOW": "2026-12-20T10:09:00Z"})
        self.assertEqual(p2.returncode, 0)
        self.assertEqual(self.calls(), ["g1"])

        # Another user has its own cache entry
        p3 = self.run_quota("--user", "g2", "--json")
        self.assertEqual(p3.returncode, 0)
        self.assertEqual(json.loads(p3.stdout)["five_hour"], 8)
        self.assertEqual(self.calls(), ["g1", "g2"])

        # Past 10 minutes: refreshes
        self.set_out(
            "g1",
            "Gemini Models\tWeekly Limit Remaining\t70%\t2026-12-25T13:38:03Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t90%\t2026-12-20T15:00:00Z\n",
        )
        p4 = self.run_quota("--user", "g1", "--json", env_extra={"AGENT_QUOTA_NOW": "2026-12-20T10:11:00Z"})
        self.assertEqual(json.loads(p4.stdout)["weekly"], 70)
        self.assertEqual(self.calls(), ["g1", "g2", "g1"])

    def test_auth_and_unknown_states(self):
        self.set_out("g1", "", rc=1, err="Error: not signed in, please run login")
        p = self.run_quota("--user", "g1", "--json")
        self.assertNotEqual(p.returncode, 0)
        d = json.loads(p.stdout)
        self.assertEqual(d["state"], "auth")
        self.assertIsNone(d["weekly"])
        self.assertIsNone(d["five_hour"])

        self.set_out("g2", "garbage output without tabs", rc=0)
        p2 = self.run_quota("--user", "g2", "--json")
        self.assertNotEqual(p2.returncode, 0)
        d2 = json.loads(p2.stdout)
        self.assertEqual(d2["state"], "unknown")
        self.assertIsNone(d2["weekly"])
        self.assertIsNone(d2["five_hour"])

    def test_plain_text_output(self):
        self.set_out(
            "g1",
            "Gemini Models\tWeekly Limit Remaining\t80%\t2026-12-25T13:38:03Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t55%\t2026-12-20T15:00:00Z\n",
        )
        p = self.run_quota("--user", "g1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ok", p.stdout)
        self.assertIn("80", p.stdout)
        self.assertIn("55", p.stdout)


class BuildDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        for d in ("conf", "next", "state", "logs", "quota", "bin", "bt-state", "home", "proc", "clones", "cgroup"):
            (t / d).mkdir()

        # routines.env: two agy accounts + one claude account
        (t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main g1:agy g2:agy"\n'
            'LABEL_g1="google-one"\n'
            'LABEL_g2="google-two"\n'
        )

        # fake tracker: next --json reads $FAKE/next/<project>.json; note/block log calls
        (t / "bin" / "tracker").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/tracker.log"\n'
            'if [ "$1" = "next" ]; then\n'
            '  proj=""\n'
            '  for ((i=1; i<=$#; i++)); do\n'
            '    if [ "${!i}" = "--project" ]; then j=$((i+1)); proj="${!j}"; fi\n'
            '  done\n'
            '  cat "$FAKE/next/$proj.json" 2>/dev/null || echo \'{"next":{"kind":"NONE"}}\'\n'
            '  exit 0\n'
            'fi\n'
            '[ "$1" = show ] && cat "$FAKE/show.json" 2>/dev/null\n'
            'exit 0\n'
        )
        # fake merge-path-check
        (t / "bin" / "merge-path-check").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/mp.log"\n'
            'msg=$(cat "$FAKE/mp.msg" 2>/dev/null || echo ok)\n'
            'rc=$(cat "$FAKE/mp.rc" 2>/dev/null || echo 0)\n'
            'echo "$msg"\n'
            'exit "$rc"\n'
        )
        # fake gh-push-canary
        (t / "bin" / "gh-push-canary").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/canary.log"\n'
            'w=$(cat "$FAKE/canary.word" 2>/dev/null || echo ok)\n'
            'echo "$w"\n'
            '[ "$w" = "ok" ] || exit 2\n'
        )
        # fake agy usage command (used by real agent-quota)
        (t / "bin" / "fake-agy-usage").write_text(
            "#!/bin/bash\n"
            'u="${1:-$AGENT_QUOTA_USER}"\n'
            'rc=$(cat "$FAKE/quota/$u.rc" 2>/dev/null || echo 0)\n'
            'if [ -f "$FAKE/quota/$u.out" ]; then\n'
            '  cat "$FAKE/quota/$u.out"\n'
            'else\n'
            '  printf "Gemini Models\\tWeekly Limit Remaining\\t80%%\\t2026-12-27T00:00:00Z\\n"\n'
            '  printf "Gemini Models\\tFive Hour Limit Remaining\\t90%%\\t2026-12-20T15:00:00Z\\n"\n'
            'fi\n'
            '[ -f "$FAKE/quota/$u.err" ] && cat "$FAKE/quota/$u.err" >&2 || true\n'
            'exit "$rc"\n'
        )
        # fake build-task: logs args, optionally sleeps or exits with a configured code
        (t / "bin" / "build-task").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/builds.log"\n'
            'if [ -f "$FAKE/build.sleep" ]; then\n'
            '  sleep "$(cat "$FAKE/build.sleep")"\n'
            'fi\n'
            'exit "$(cat "$FAKE/build.rc" 2>/dev/null || echo 0)"\n'
        )
        # fake claude-notify
        (t / "bin" / "claude-notify").write_text(
            "#!/bin/bash\n"
            'k=log\n'
            'if [ "${1:-}" = "--kind" ]; then k=$2; shift 2; fi\n'
            'printf "%s|%s\\n" "$k" "$1" >> "$FAKE/notify.log"\n'
            'echo sent\n'
        )
        # fake gh (for merged PR checks)
        (t / "bin" / "gh").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/gh.log"\n'
            'if [ -f "$FAKE/gh.json" ]; then cat "$FAKE/gh.json"; exit 0; fi\n'
            'exit 1\n'
        )
        # fake lane-gate: logs the lane, exits with the number in $FAKE/gate (default 0 = run, 10 = skip)
        (t / "bin" / "lane-gate").write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$FAKE/gate.log"\n'
            'echo "still blocked"\n'
            'exit "$(cat "$FAKE/gate" 2>/dev/null || echo 0)"\n'
        )
        # fake claude-routine (for routine-dispatch comparison)
        (t / "bin" / "claude-routine").write_text(
            "#!/bin/bash\n"
            'echo "$1 $DISPATCH_PROFILE" >> "$FAKE/claude_starts.log"\n'
        )
        # wrapper for agent-accounts inside the temp dir so AGENT_ACCOUNTS_BIN never leaks to the host
        (t / "bin" / "agent-accounts").write_text(
            f'#!/bin/bash\nexec "{BIN / "agent-accounts"}" "$@"\n'
        )
        for n in ("claude", "agy"):   # T-271: dispatch checks the runner binaries; CI has neither
            (t / "bin" / f"fake-{n}").write_text("#!/bin/bash\nexit 0\n")
        for f in (t / "bin").iterdir():
            f.chmod(0o755)

        strip_env = {
            "MODEL_FOR_HARNESS", "AGENT_ACCOUNT_FIRST", "MODEL_FOR_OUT_GROUPS",
            "MODEL_FOR_ROUTING", "AGENT_LIB_DIR", "MODEL_FOR_REPO",
            "CLAUDE_PROFILES", "AGY_LANES", "AGY_UNTIL",
            "AGENT_QUOTA_TTL", "RUNS_PRICES", "PR_INTAKE_CONF_DIR",
            "BUILD_DISPATCH_DISK_PATH", "BUILD_DISPATCH_MIN_FREE_GB", "BUILD_DISPATCH_MAX_MACHINE",
            "BUILD_DISPATCH_MODEL_FOR", "BUILD_DISPATCH_TASK_DOC",
            "DISPATCH_LIMIT_HOURS", "SWITCH_SYSTEMCTL", "SWITCH_TASK_DOC",
        }
        self.now_str = "2026-12-20T10:00:00Z"
        routing = json.loads((REPO / "lib" / "routing.json").read_text())
        routing["harness_allowed"]["*"] = ["agy", "claude"]   # the fixture repos are ours
        (t / "routing.json").write_text(json.dumps(routing))
        self.env = dict(
            {k: v for k, v in os.environ.items() if k not in strip_env},  # a host/builder pin must not change a fixture
            HOME=str(t / "home"),
            FAKE=str(t),
            CLAUDE_BIN=str(t / "bin" / "fake-claude"),
            AGY_BIN=str(t / "bin" / "fake-agy"),
            BUILD_TASK_STATE_DIR=str(t / "bt-state"),
            AGENT_ACCOUNTS_BIN=str(t / "bin" / "agent-accounts"),
            BUILD_DISPATCH_CONF_DIR=str(t / "conf"),
            BUILD_DISPATCH_STATE=str(t / "state"),
            BUILD_DISPATCH_LOG_DIR=str(t / "logs"),
            BUILD_DISPATCH_LOCK=str(t / "state" / "build-dispatch.lock"),
            BUILD_DISPATCH_TRACKER=str(t / "bin" / "tracker"),
            BUILD_DISPATCH_MERGE_PATH=str(t / "bin" / "merge-path-check"),
            BUILD_DISPATCH_CANARY=str(t / "bin" / "gh-push-canary"),
            BUILD_DISPATCH_QUOTA=str(AGENT_QUOTA),
            BUILD_DISPATCH_BUILD_TASK=str(t / "bin" / "build-task"),
            BUILD_DISPATCH_LANE_GATE=str(t / "bin" / "lane-gate"),
            BUILD_DISPATCH_NOTIFY=str(t / "bin" / "claude-notify"),
            BUILD_DISPATCH_RUNS=str(RUNS),
            BUILD_DISPATCH_GH=str(t / "bin" / "gh"),
            BUILD_DISPATCH_SWITCH=str(ROUTINE_SWITCH),
            BUILD_DISPATCH_FREE_GB="25",
            BUILD_DISPATCH_NOW=self.now_str,
            MODEL_FOR_ROUTING=str(t / "routing.json"),
            AGENT_QUOTA_CMD=str(t / "bin" / "fake-agy-usage"),
            AGENT_QUOTA_CACHE_DIR=str(t / "state" / "quota-cache"),
            AGENT_QUOTA_NOW=self.now_str,
            AGENT_ACCOUNTS_ENV=str(t / "conf" / "routines.env"),
            RUNS_FILE=str(t / "runs.jsonl"),
            RUNS_CGROUP=str(t / "cgroup"),
            RUNS_NOW=self.now_str,
            SWITCH_FILE=str(t / "state" / "switch.json"),
            SWITCH_AUDIT=str(t / "state" / "switch-audit.jsonl"),
            SWITCH_CONF_DIR=str(t / "conf"),
            SWITCH_NOTIFY=str(t / "bin" / "claude-notify"),
            SWITCH_TRACKER=str(t / "bin" / "tracker"),
            TASK_DOC_CLONES=str(t / "clones"),
            TRACKER_BIN=str(t / "bin" / "tracker"),
            # For routine-dispatch tests
            DISPATCH_CONF_DIR=str(t / "conf"),
            DISPATCH_HOME=str(t / "home"),
            DISPATCH_TRACKER=str(t / "bin" / "tracker"),
            DISPATCH_START=str(t / "bin" / "claude-routine"),
            DISPATCH_RUNS="true",
            DISPATCH_STATE=str(t / "state"),
            DISPATCH_NOTIFY=str(t / "bin" / "claude-notify"),
            DISPATCH_CANARY=str(t / "bin" / "gh-push-canary"),
            DISPATCH_MERGE_PATH=str(t / "bin" / "merge-path-check"),
            DISPATCH_GH=str(t / "bin" / "gh"),
            DISPATCH_LANE_GATE=str(t / "bin" / "lane-gate"),
            DISPATCH_SWITCH=str(ROUTINE_SWITCH),
            DISPATCH_PROC=str(t / "proc"),
            DISPATCH_SLOTS="2",
        )

    def add_lane(self, name, repo=None, code_repo=None, runner=None, task="T-10", doc="docs/t10.md",
                 kind="NEW", prio="P1", updated="2026-12-19T00:00Z", extra_conf="", gate="bash t.sh"):
        repo = repo or name
        code_repo = code_repo or f"org/{repo}"
        lines = [
            "PROFILE=main",
            f"REPO={repo}",
            f"CODE_REPO={code_repo}",
            "TRACKER_REPO=org/tracker",
            "DISPATCH=1",
        ]
        if runner:
            lines.append(f"RUNNER={runner}")
        if gate:
            lines.append(f"GATE='{gate}'")
        if extra_conf:
            lines.append(extra_conf)
        (self.t / "conf" / f"{name}.conf").write_text("\n".join(lines) + "\n")
        if task:
            row = {"task": task, "priority": prio, "type": "feature", "updated": updated, "doc": doc}
            key = "leftover" if kind == "LEFTOVER" else "new"
            (self.t / "next" / f"{name}.json").write_text(json.dumps({
                "next": {"kind": kind, "task": task, "type": "feature"},
                "new": [row] if key == "new" else [],
                "leftover": [row] if key == "leftover" else [],
            }))
        else:
            (self.t / "next" / f"{name}.json").write_text(json.dumps({"next": {"kind": "NONE"}, "new": [], "leftover": []}))

    def set_quota(self, user, weekly, five_hour, weekly_reset="2026-12-27T00:00:00Z",
                  five_hour_reset="2026-12-20T14:30:00Z"):
        (self.t / "quota" / f"{user}.out").write_text(
            f"Gemini Models\tWeekly Limit Remaining\t{weekly}%\t{weekly_reset}\n"
            f"Gemini Models\tFive Hour Limit Remaining\t{five_hour}%\t{five_hour_reset}\n"
        )
        (self.t / "quota" / f"{user}.rc").write_text("0")

    def set_quota_auth(self, user):
        (self.t / "quota" / f"{user}.out").write_text("")
        (self.t / "quota" / f"{user}.err").write_text("not signed in: please login\n")
        (self.t / "quota" / f"{user}.rc").write_text("1")

    def set_quota_unknown(self, user):
        (self.t / "quota" / f"{user}.out").write_text("unexpected output\n")
        (self.t / "quota" / f"{user}.err").write_text("")
        (self.t / "quota" / f"{user}.rc").write_text("1")

    def run_switch(self, *args, rc=0):
        p = subprocess.run([str(ROUTINE_SWITCH), *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, rc, p.stderr + p.stdout)
        return p.stdout

    @staticmethod
    def _build_state_key(sf, st, data):
        run_id = data.get("run")
        return ("run", run_id) if run_id else ("stat", st.st_ino, st.st_mtime_ns)

    def _build_state_snapshot(self):
        builds_dir = self.t / "state" / "builds"
        snap = {}
        if builds_dir.is_dir():
            for sf in builds_dir.glob("*.json"):
                try:
                    st = sf.stat()
                    data = json.loads(sf.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                snap[sf] = self._build_state_key(sf, st, data)
        return snap

    def wait_for_builds(self, before=None, timeout=10.0):
        """Wait up to timeout seconds for builds started after `before` to leave 'running'."""
        before = {} if before is None else before
        builds_dir = self.t / "state" / "builds"
        deadline = time.monotonic() + timeout
        while True:
            pending = []
            if builds_dir.is_dir():
                for sf in sorted(builds_dir.glob("*.json")):
                    try:
                        st = sf.stat()
                        data = json.loads(sf.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if before.get(sf) == self._build_state_key(sf, st, data):
                        continue
                    if data.get("status") == "running":
                        pending.append(sf.name)
            if not pending:
                return
            if time.monotonic() >= deadline:
                self.fail(f"build(s) still running after {timeout}s: {', '.join(pending)}")
            time.sleep(0.02)

    def wait_for_lines(self, path, count=1, timeout=10.0):
        """Wait up to timeout seconds until `path` contains at least `count` lines."""
        deadline = time.monotonic() + timeout
        while True:
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            if len(lines) >= count:
                return lines
            if time.monotonic() >= deadline:
                self.fail(f"{path.name} had {len(lines)} line(s) after {timeout}s, expected >= {count}")
            time.sleep(0.02)

    def run_build(self, *args, now=None, env_extra=None, wait_builds=True):
        env = dict(self.env, **(env_extra or {}))
        if now:
            env["BUILD_DISPATCH_NOW"] = now
            env["AGENT_QUOTA_NOW"] = now
            env["RUNS_NOW"] = now
        before = self._build_state_snapshot() if wait_builds else None
        p = subprocess.run([sys.executable, str(BUILD_DISPATCH), *args], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        if wait_builds:
            self.wait_for_builds(before)
        return p.stdout

    def run_claude_dispatch(self):
        p = subprocess.run([str(ROUTINE_DISPATCH)], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        return p.stdout

    def builds(self):
        p = self.t / "builds.log"
        return p.read_text().splitlines() if p.exists() else []

    def claude_starts(self):
        p = self.t / "claude_starts.log"
        return p.read_text().splitlines() if p.exists() else []

    def notifications(self):
        p = self.t / "notify.log"
        return [tuple(line.split("|", 1)) for line in p.read_text().splitlines()] if p.exists() else []

    def ledger_rows(self):
        p = self.t / "runs.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []

    def tracker_calls(self):
        p = self.t / "tracker.log"
        return p.read_text().splitlines() if p.exists() else []

    def set_groups(self, user, gemini, claude):
        rows = []
        for group, (weekly, five) in (("Gemini Models", gemini), ("Claude and GPT models", claude)):
            rows.append(f"{group}\tWeekly Limit Remaining\t{weekly}%\t2026-12-27T00:00:00Z\n")
            rows.append(f"{group}\tFive Hour Limit Remaining\t{five}%\t2026-12-20T14:30:00Z\n")
        (self.t / "quota" / f"{user}.out").write_text("".join(rows))

    def test_gemini_out_starts_agy_with_its_claude_model(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.set_groups("g1", (0, 0), (30, 99))
        self.set_groups("g2", (0, 0), (30, 99))
        self.assertIn("would start alpha (T-1) on g1 (model claude-sonnet-5-5-medium)", self.run_build("--dry-run"))
        (self.t / "bin" / "build-task").write_text('#!/bin/bash\necho "$* out=${MODEL_FOR_OUT_GROUPS:-}" >> "$FAKE/builds.log"\n')
        self.run_build()
        self.assertEqual(self.builds(), ["T-1 --project alpha --user g1 out=gemini"])

    def test_claude_group_keeps_a_reserve_for_reviews(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.set_groups("g1", (0, 0), (19, 99))
        self.set_groups("g2", (0, 0), (19, 99))
        out = self.run_build("--dry-run")
        self.assertNotIn("on g1", out)
        self.assertNotIn("on g2", out)

    def test_both_groups_out_is_no_agy_build(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.set_groups("g1", (0, 0), (0, 0))
        self.set_groups("g2", (0, 0), (0, 0))
        out = self.run_build("--dry-run")  # a real tick starts its build detached and late: its absence proves nothing
        self.assertNotIn("on g1", out)
        self.assertNotIn("on g2", out)

    def test_gemini_with_quota_stays_first_choice(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.set_groups("g1", (50, 50), (0, 0))
        self.assertIn("would start alpha (T-1) on g1 (model gemini-helium-high)", self.run_build("--dry-run"))

    def test_both_runners_and_rollback(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.add_lane("beta", task="T-2")  # default runner is claude

        out_b = self.run_build()
        out_c = self.run_claude_dispatch()
        self.assertEqual(self.builds(), ["T-1 --project alpha --user g1"], out_b)
        self.assertEqual(self.claude_starts(), ["beta main"], out_c)
        self.assertIn("alpha: skipped, runner is build-task", out_c)

        # Ledger start line has harness agy
        rows = self.ledger_rows()
        self.assertTrue(any(r.get("routine") == "alpha" and r.get("harness") == "agy" and r.get("account") == "g1" for r in rows), rows)

        # Rollback alpha to claude overrides RUNNER=build-task in conf
        self.run_switch("runner", "alpha", "claude")
        self.assertEqual(self.run_switch("runner", "alpha").strip(), "claude")
        (self.t / "builds.log").unlink()
        (self.t / "claude_starts.log").unlink()
        (self.t / "runs.jsonl").unlink()
        self.run_build()
        self.assertEqual(self.builds(), [])
        self.run_claude_dispatch()
        self.assertEqual(self.claude_starts(), ["alpha main"])

    def add_rows(self, name, rows, kind="NEW"):
        """Rows are (task, risk); tracker next's own pick is the first one, as for a lead."""
        body = [{"task": t, "priority": "P1", "type": "feature", "updated": "2026-12-19T00:00Z", "doc": "", "risk": r} for t, r in rows]
        key = "leftover" if kind == "LEFTOVER" else "new"
        (self.t / "next" / f"{name}.json").write_text(json.dumps({
            "next": {"kind": kind, "task": rows[0][0], "type": "feature"},
            "new": body if key == "new" else [], "leftover": body if key == "leftover" else [],
        }))

    def test_lead_run_project_small_row_goes_to_build_task_normal_and_risky_stay(self):
        self.add_lane("lead", task="T-1")   # runner is claude: an Opus lead
        self.add_rows("lead", [("T-1", "normal"), ("T-2", "small"), ("T-3", "risky")])
        out = self.run_build("--dry-run")
        self.assertIn("would start lead (T-2) on g1", out)   # T-251 done-when 4: the dry run names the card and its project
        self.assertEqual(self.builds(), [])
        self.run_build()
        self.assertEqual(self.builds(), ["T-2 --project lead --user g1"])
        self.add_rows("lead", [("T-1", "normal"), ("T-3", "risky")])
        (self.t / "builds.log").unlink()
        self.run_build()
        self.assertEqual(self.builds(), [])

    def test_lead_skips_a_row_build_task_holds(self):
        self.add_lane("lead", task="T-2")
        self.add_rows("lead", [("T-2", "small")])
        (self.t / "state" / "builds").mkdir()
        (self.t / "state" / "builds" / "lead.json").write_text(json.dumps(
            {"lane": "lead", "task": "T-2", "status": "running", "pid": 999999, "run": "r1"}))
        out = self.run_claude_dispatch()
        self.assertEqual(self.claude_starts(), [], out)
        self.add_rows("lead", [("T-4", "normal")])   # another card is the lead's
        self.run_claude_dispatch()
        self.assertEqual(self.claude_starts(), ["lead main"])

    def test_build_task_project_is_unchanged_by_small_rows(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.add_rows("alpha", [("T-1", "normal"), ("T-2", "small")])
        self.run_build()
        self.assertEqual(self.builds(), ["T-1 --project alpha --user g1"])

    def test_switch_off_blocks_both_runners(self):
        self.add_lane("alpha", runner="build-task", task="T-1")
        self.add_lane("beta", task="T-2")
        self.run_switch("off")
        out_b = self.run_build()
        out_c = self.run_claude_dispatch()
        self.assertEqual(self.builds(), [], out_b)
        self.assertEqual(self.claude_starts(), [], out_c)
        self.assertIn("alpha: switched off", out_b)
        self.assertIn("beta: switched off", out_c)

        # Pause one lane under build-task
        self.run_switch("on")
        self.run_switch("pause", "alpha")
        self.run_build()
        self.assertEqual(self.builds(), [])

    def test_lane_conf_without_gate_is_not_started_one_blocked_config_row(self):
        self.add_lane("nogate", runner="build-task", task="T-7", gate="")
        for _ in range(2):   # two ticks
            out = self.run_build()
            self.assertIn("lane nogate has no usable GATE= in its conf", out)
        self.assertEqual(self.builds(), [])
        rows = [r for r in self.ledger_rows() if r.get("routine") == "nogate"]
        self.assertEqual([r.get("result") for r in rows], ["blocked:config"], rows)
        self.assertEqual(rows[0].get("tokens_in"), 0)
        self.assertEqual(rows[0].get("tokens_out"), 0)
        self.assertEqual(rows[0].get("why"), "lane nogate has no usable GATE= in its conf")
        sent = [n for n in self.notifications() if "nogate" in n[1]]
        self.assertEqual(len(sent), 1, self.notifications())
        self.assertNotEqual(sent[0][0], "log", sent)   # claude-notify never sends kind log to Telegram
        # next UTC day: one more row, one more line
        self.run_build(now="2026-12-23T10:00:00Z")
        rows = [r for r in self.ledger_rows() if r.get("routine") == "nogate" and r.get("result") == "blocked:config"]
        self.assertEqual(len(rows), 2, rows)
        # once the conf has a GATE= the lane starts
        self.add_lane("nogate", runner="build-task", task="T-7")
        self.run_build()
        self.assertEqual(len(self.builds()), 1, self.builds())

    def test_missing_runner_binary_starts_nothing_and_writes_one_blocked_config_row(self):
        # T-271: agy resolves, claude does not (the agy-1 case): no build, one row naming it, and a GATE= block earlier in
        # the day does not hide it
        self.add_lane("norun", runner="build-task", task="T-8", gate="")
        self.run_build()
        self.add_lane("norun", runner="build-task", task="T-8")
        gone = {"CLAUDE_BIN": str(self.t / "bin" / "gone")}
        for _ in range(2):
            out = self.run_build(env_extra=gone)
            self.assertIn("runner missing", out)
        self.assertEqual(self.builds(), [])
        rows = [r for r in self.ledger_rows() if r.get("routine") == "norun" and "claude" in str(r.get("why"))]
        self.assertEqual([r.get("result") for r in rows], ["blocked:config"], rows)
        self.assertEqual(rows[0].get("tokens_in"), 0)
        self.run_build()   # binary back: it starts
        self.assertEqual(len(self.builds()), 1, self.builds())

    def test_failed_checks_write_one_zero_token_blocked_row_per_lane_reason_day(self):
        # 1. A row without a doc is built: the card is the spec
        self.add_lane("nodoc", runner="build-task", task="T-5", doc="")
        self.assertIn("would start nodoc (T-5)", self.run_build("--dry-run"))
        (self.t / "next" / "nodoc.json").unlink()

        # 2. merge-path-check blocks NEW
        self.add_lane("mp", runner="build-task", task="T-6", doc="docs/t6.md")
        (self.t / "mp.msg").write_text("5 open PRs wait to merge\n")
        (self.t / "mp.rc").write_text("2")
        out = self.run_build()
        self.assertIn("merge path blocked", out)
        self.assertEqual(self.builds(), [])
        mp_rows = [r for r in self.ledger_rows() if r.get("routine") == "mp" and r.get("result") == "blocked:merge-path"]
        self.assertEqual(len(mp_rows), 1, mp_rows)
        self.assertEqual(mp_rows[0].get("tokens_in"), 0)

        # 3. gh-push-canary blocks
        (self.t / "mp.rc").write_text("0")
        (self.t / "canary.word").write_text("email_unverified\n")
        out = self.run_build()
        self.assertIn("GitHub refuses pushes", out)
        self.assertEqual(self.builds(), [])
        gh_rows = [r for r in self.ledger_rows() if r.get("routine") == "mp" and r.get("result") == "blocked:github"]
        self.assertEqual(len(gh_rows), 1, gh_rows)
        self.assertEqual(gh_rows[0].get("tokens_in"), 0)

        # 4. Under 5 GB free disk
        (self.t / "canary.word").write_text("ok\n")
        out = self.run_build(env_extra={"BUILD_DISPATCH_FREE_GB": "4.2"})
        self.assertIn("disk", out.lower())
        self.assertEqual(self.builds(), [])
        disk_rows = [r for r in self.ledger_rows() if r.get("routine") == "mp" and r.get("result") == "blocked:disk"]
        self.assertEqual(len(disk_rows), 1, disk_rows)
        self.assertEqual(disk_rows[0].get("tokens_in"), 0)

        # 5. Next day writes a new row if still blocked
        self.run_build(now="2026-12-21T10:00:00Z", env_extra={"BUILD_DISPATCH_FREE_GB": "4.2"})
        disk_rows = [r for r in self.ledger_rows() if r.get("routine") == "mp" and r.get("result") == "blocked:disk"]
        self.assertEqual(len(disk_rows), 2, disk_rows)

    def test_first_account_out_both_out_reset_passed_and_agy_lanes(self):
        (self.t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main g1:agy g2:agy"\n'
            'AGY_LANES="g1=repo1,repo2 g2=*"\n'
            'LABEL_g1="google-one"\n'
            'LABEL_g2="google-two"\n'
        )
        self.add_lane("alpha", repo="repo1", runner="build-task", task="T-10")
        # g1 under 10% five_hour -> falls over to g2 (*)
        self.set_quota("g1", 80, 9, five_hour_reset="2026-12-20T12:00:00Z")
        self.set_quota("g2", 75, 50, five_hour_reset="2026-12-20T14:00:00Z")
        self.run_build()
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g2"])

        # Both out -> nothing starts, never starts claude, one digest line per UTC day with earliest reset
        (self.t / "builds.log").unlink()
        self.set_quota("g1", 80, 5, five_hour_reset="2026-12-20T11:30:00Z")
        self.set_quota("g2", 5, 50, weekly_reset="2026-12-23T00:00:00Z")
        out = self.run_build(now="2026-12-20T10:15:00Z")
        self.assertEqual(self.builds(), [], out)
        self.assertEqual(self.claude_starts(), [])
        # Second tick same day -> still only one digest line
        self.run_build(now="2026-12-20T10:25:00Z")
        digests = [m for k, m in self.notifications() if k == "digest"]
        self.assertEqual(len(digests), 1, digests)
        self.assertIn("2026-12-20T11:30:00Z", digests[0])

        # Reset passed (11:35Z > 11:30Z) and g1 has quota again -> starts on g1
        self.set_quota("g1", 80, 100, five_hour_reset="2026-12-20T16:30:00Z")
        self.run_build(now="2026-12-20T11:35:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g1"])

    def test_unknown_never_counts_as_quota_and_signed_out_digest(self):
        self.add_lane("alpha", runner="build-task", task="T-10")
        self.set_quota_auth("g1")
        self.set_quota_unknown("g2")
        self.run_build()
        self.assertEqual(self.builds(), [])
        # Second tick same day: only one signed-out digest for g1, naming label only
        self.run_build(now="2026-12-20T10:15:00Z")
        auth_msgs = [m for k, m in self.notifications() if k == "digest" and "signed out" in m.lower()]
        self.assertEqual(len(auth_msgs), 1, auth_msgs)
        self.assertIn("google-one", auth_msgs[0])
        self.assertNotIn("@", auth_msgs[0])

    def test_ledger_five_hour_cooldown_skips_account(self):
        self.add_lane("alpha", runner="build-task", task="T-10")
        (self.t / "runs.jsonl").write_text(
            json.dumps({
                "run": "r1", "start": "2026-12-20T07:00:00Z", "end": "2026-12-20T07:30:00Z",
                "routine": "alpha", "project": "alpha", "account": "g1", "harness": "agy",
                "result": "failed:limit",
            }) + "\n"
        )
        self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g2"])

    def test_limit_reset_at_stored_and_honored_early_and_weekly(self):
        # 1. A build ending on limit with reset_at saves it in state, own result, and closed ledger row.
        self.set_quota("g1", 80, 80); self.set_quota("g2", 80, 80)
        self.add_lane("alpha", runner="build-task", task="T-42")
        self.fake_build(
            6, status="limit", step="build",
            reason="limit reset_at=2026-12-28T16:00:00Z",
            reset_at="2026-12-28T16:00:00Z",
        )
        self.run_build(now="2026-12-28T15:12:00Z")
        sf = self.t / "state" / "builds" / "alpha.json"
        st = json.loads(sf.read_text())
        self.assertEqual(st.get("reset_at"), "2026-12-28T16:00:00Z")
        # Next tick closes the waiting row and carries reset_at onto the ledger row.
        self.run_build(now="2026-12-28T15:13:00Z")
        closed = [r for r in self.ledger_rows() if r.get("account") == "g1" and r.get("result") == "limit"]
        self.assertTrue(closed, self.ledger_rows())
        self.assertEqual(closed[0].get("reset_at"), "2026-12-28T16:00:00Z")

        # 2. A 5-hour limit row at 15:12 UTC with reset_at 16:00 UTC blocks at 15:59 and frees at 16:01 (not 20:12).
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "bin" / "build-task").write_text('#!/bin/bash\necho "$*" >> "$FAKE/builds.log"\n')
        (self.t / "builds.log").unlink(missing_ok=True)
        (self.t / "runs.jsonl").write_text(json.dumps({
            "run": "3ee8afb4", "start": "2026-12-28T15:00:00Z", "end": "2026-12-28T15:12:00Z",
            "routine": "alpha", "project": "alpha", "account": "g1", "harness": "agy",
            "result": "limit", "reset_at": "2026-12-28T16:00:00Z",
        }) + "\n")
        self.run_build(now="2026-12-28T15:59:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g2"])
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "builds.log").unlink(missing_ok=True)
        self.run_build(now="2026-12-28T16:01:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])

        # 3. A weekly limit resetting in 3 days keeps the account out at +6 hours.
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "builds.log").unlink(missing_ok=True)
        weekly = {
            "run": "w1", "start": "2026-12-28T10:00:00Z", "end": "2026-12-28T10:00:00Z",
            "routine": "alpha", "project": "alpha", "account": "g1", "harness": "agy",
            "result": "failed:limit", "reset_at": "2026-12-31T10:00:00Z",
        }
        (self.t / "runs.jsonl").write_text(json.dumps(weekly) + "\n")
        self.run_build(now="2026-12-28T16:00:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g2"])

        # 4. A later passing account-check ends the weekly block early.
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "builds.log").unlink(missing_ok=True)
        ok_check = {
            "run": "ok1", "start": "2026-12-28T15:30:00Z", "end": "2026-12-28T15:30:00Z",
            "routine": "account-check", "project": "accounts", "account": "g1",
            "result": "done",
        }
        (self.t / "runs.jsonl").write_text(json.dumps(weekly) + "\n" + json.dumps(ok_check) + "\n")
        self.run_build(now="2026-12-28T16:00:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])

        # 5. A limit row without reset_at still blocks for 5 hours (+4h59m blocked, +5h01m free).
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "builds.log").unlink(missing_ok=True)
        no_reset = {
            "run": "nr1", "start": "2026-12-28T10:00:00Z", "end": "2026-12-28T10:00:00Z",
            "routine": "alpha", "project": "alpha", "account": "g1", "harness": "agy",
            "result": "failed:limit",
        }
        (self.t / "runs.jsonl").write_text(json.dumps(no_reset) + "\n")
        self.run_build(now="2026-12-28T14:59:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g2"])
        (self.t / "state" / "builds" / "alpha.json").unlink(missing_ok=True)
        (self.t / "builds.log").unlink(missing_ok=True)
        self.run_build(now="2026-12-28T15:01:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])

    def test_blocked_billing_does_not_cooldown_account_while_failed_billing_does(self):
        """T-141: project/CI blocked:billing must not bench a healthy account for 5 h; account failed:billing still does."""
        self.add_lane("alpha", runner="build-task", task="T-10")
        (self.t / "runs.jsonl").write_text(
            json.dumps({
                "run": "b1", "start": "2026-12-20T09:00:00Z", "end": "2026-12-20T09:10:00Z",
                "routine": "other", "project": "other", "account": "g1", "harness": "agy",
                "result": "blocked:billing", "why": "bh-client org billing blocks CI",
            }) + "\n"
        )
        self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g1"])

        # Account billing failure (account-check failed:billing) still cools the account down for 5 h,
        # and a Claude builder account with blocked:billing is still picked when Gemini quota is out.
        (self.t / "builds.log").unlink()
        (self.t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main alt alt2 g1:agy g2:agy"\nCLAUDE_PLANNER="main"\nCLAUDE_BUILDERS="main alt alt2"\n'
        )
        (self.t / "bin" / "build-task").write_text(
            '#!/bin/bash\necho "$* only=${MODEL_FOR_HARNESS:-} first=${AGENT_ACCOUNT_FIRST:-}" >> "$FAKE/builds.log"\n'
        )
        self.set_quota("g1", 80, 0); self.set_quota("g2", 80, 0)
        (self.t / "runs.jsonl").write_text(
            json.dumps({
                "run": "b2", "start": "2026-12-20T09:00:00Z", "end": "2026-12-20T09:10:00Z",
                "routine": "other", "project": "other", "account": "alt", "harness": "claude",
                "result": "blocked:billing", "why": "bh-client org billing blocks CI",
            }) + "\n"
        )
        self.run_build(now="2026-12-20T10:20:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha only=claude first=alt"])

        # failed:billing benches alt (even if a later account-check returns failed:unknown), so build-dispatch picks alt2
        (self.t / "builds.log").unlink()
        (self.t / "runs.jsonl").write_text(
            json.dumps({
                "run": "b3", "start": "2026-12-20T09:00:00Z", "end": "2026-12-20T09:10:00Z",
                "routine": "account-check", "project": "accounts", "account": "alt", "harness": "claude",
                "result": "failed:billing", "why": "payment past due",
            }) + "\n" +
            json.dumps({
                "run": "b4", "start": "2026-12-20T09:30:00Z", "end": "2026-12-20T09:31:00Z",
                "routine": "account-check", "project": "accounts", "account": "alt", "harness": "claude",
                "result": "failed:unknown", "why": "timeout",
            }) + "\n"
        )
        self.run_build(now="2026-12-20T10:30:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha only=claude first=alt2"])

    def test_gemini_out_builds_carry_on_with_claude_builder_accounts_never_the_planner(self):
        (self.t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main alt alt2 g1:agy g2:agy"\nCLAUDE_PLANNER="main"\nCLAUDE_BUILDERS="main alt alt2"\n')
        (self.t / "bin" / "build-task").write_text(
            '#!/bin/bash\necho "$* only=${MODEL_FOR_HARNESS:-} first=${AGENT_ACCOUNT_FIRST:-}" >> "$FAKE/builds.log"\n')
        self.add_lane("alpha", runner="build-task", task="T-10")
        self.run_build()
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g1 only= first="], "Gemini first while it has quota")
        self.set_quota("g1", 80, 0); self.set_quota("g2", 80, 0)
        later = "2026-12-20T10:20:00Z"
        self.run_build(now=later)
        self.assertEqual(self.builds()[-1], "T-10 --project alpha only=claude first=alt")
        row = {"run": "x1", "start": later, "end": later, "routine": "alpha", "project": "alpha", "harness": "claude", "result": "limit"}
        with open(self.t / "runs.jsonl", "a") as fh:
            fh.write(json.dumps({**row, "account": "alt"}) + "\n")
        self.run_build(now="2026-12-20T10:40:00Z")
        self.assertEqual(self.builds()[-1], "T-10 --project alpha only=claude first=alt2")
        with open(self.t / "runs.jsonl", "a") as fh:
            fh.write(json.dumps({**row, "run": "x2", "account": "alt2", "start": "2026-12-20T10:41:00Z", "end": "2026-12-20T10:41:00Z"}) + "\n")
        n = len(self.builds())
        out = self.run_build(now="2026-12-20T10:50:00Z")
        self.assertEqual(len(self.builds()), n, "both builders out: wait, never the planner's account")
        self.assertIn("waits", out)

    def test_a_repo_routing_does_not_name_never_gets_a_google_account(self):
        (self.t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main alt g1:agy g2:agy"\nCLAUDE_PLANNER="main"\nCLAUDE_BUILDERS="alt"\n')
        (self.t / "bin" / "build-task").write_text(
            '#!/bin/bash\necho "$* only=${MODEL_FOR_HARNESS:-} first=${AGENT_ACCOUNT_FIRST:-}" >> "$FAKE/builds.log"\n')
        self.env["MODEL_FOR_ROUTING"] = str(REPO / "lib" / "routing.json")
        self.add_lane("alpha", runner="build-task", task="T-10")
        self.run_build()
        self.assertEqual(self.builds(), ["T-10 --project alpha only=claude first=alt"], "Google has quota, but the repo is not on the list")

    def test_end_date_near_weekly_digest_and_passed_skips_account(self):
        (self.t / "conf" / "routines.env").write_text(
            'CLAUDE_PROFILES="main g1:agy g2:agy"\n'
            'AGY_UNTIL="g1=2027-01-10 g2=2027-07-01"\n'
            'LABEL_g1="google-one"\n'
            'LABEL_g2="google-two"\n'
        )
        self.add_lane("alpha", runner="build-task", task="T-10")
        # 21 days before 2027-01-10 -> within 30 days: sends one digest per week, still uses g1
        self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g1"])
        # 2 days later: same week -> no second digest
        (self.t / "builds.log").unlink()
        self.run_build(now="2026-12-22T10:00:00Z")
        until_msgs = [m for k, m in self.notifications() if k == "digest" and "2027-01-10" in m]
        self.assertEqual(len(until_msgs), 1, until_msgs)
        self.assertIn("google-one", until_msgs[0])
        # 8 days later: new week -> sends a second weekly digest
        self.run_build(now="2026-12-28T10:00:00Z")
        until_msgs = [m for k, m in self.notifications() if k == "digest" and "2027-01-10" in m]
        self.assertEqual(len(until_msgs), 2, until_msgs)

        # Past end date (2027-01-11 > 2027-01-10) -> g1 is NOT used, uses g2
        (self.t / "builds.log").unlink()
        self.run_build(now="2027-01-11T10:00:00Z")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g2"])

    def test_two_ticks_at_once_flock_prevents_overlap(self):
        self.add_lane("alpha", runner="build-task", task="T-10")
        lock_path = self.t / "state" / "build-dispatch.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            out = self.run_build(wait_builds=False)
            self.assertIn("already running", out.lower())
            self.assertEqual(self.builds(), [])
        finally:
            os.close(fd)

    def fake_build(self, rc, **result):
        f = self.t / "bin" / "build-task"
        f.write_text("#!/bin/bash\necho \"$*\" >> \"$FAKE/builds.log\"\necho '" + json.dumps(result) + "'\nexit " + str(rc) + "\n")
        f.chmod(0o755)

    def test_lane_gate_skip_starts_no_build_and_run_starts_it(self):
        self.add_lane("alpha", runner="build-task", task="T-42")
        (self.t / "gate").write_text("10")
        out = self.run_build()
        self.assertEqual(self.builds(), [], out)
        self.assertIn("lane-gate skips it", out)
        self.assertEqual((self.t / "gate.log").read_text().split(), ["alpha"])
        (self.t / "gate").write_text("0")
        self.run_build(now="2026-12-20T10:10:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])
        (self.t / "builds.log").unlink()
        (self.t / "gate").write_text("3")   # a gate that fails is no reason to hold a lane
        self.run_build(now="2026-12-20T10:20:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])
        self.assertEqual((self.t / "gate.log").read_text().split(), ["alpha", "alpha", "alpha"])
        (self.t / "builds.log").unlink()
        (self.t / "bin" / "lane-gate").unlink()   # missing gate: start as before
        self.run_build(now="2026-12-20T10:30:00Z")
        self.assertEqual(self.builds(), ["T-42 --project alpha --user g1"])

    def test_lane_gate_receives_dispatch_harness(self):
        self.add_lane("alpha", runner="build-task", task="T-42")
        (self.t / "bin" / "lane-gate").write_text(
            "#!/bin/bash\n"
            'echo "${LANE_GATE_HARNESS:-unset} $*" >> "$FAKE/gate_harness.log"\n'
            "exit 0\n"
        )
        (self.t / "bin" / "lane-gate").chmod(0o755)
        self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual((self.t / "gate_harness.log").read_text().splitlines(), ["agy alpha"])
        # Fall back to Claude when no agy accounts are listed.
        (self.t / "conf" / "routines.env").write_text('CLAUDE_PROFILES="main alt"\nCLAUDE_BUILDERS="main alt"\n')
        (self.t / "gate_harness.log").unlink()
        self.run_build(now="2026-12-20T10:10:00Z")
        self.assertEqual((self.t / "gate_harness.log").read_text().splitlines(), ["claude alpha"])

    def test_no_agy_accounts_listed_is_said_once_a_day(self):
        (self.t / "conf" / "routines.env").write_text('CLAUDE_PROFILES="main alt"\nCLAUDE_BUILDERS="main alt"\n')
        self.add_lane("alpha", runner="build-task", task="T-42")
        out = self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual(out.count("no agy accounts listed"), 1, out)
        self.assertIn("start alpha", out)
        out = self.run_build(now="2026-12-20T20:00:00Z")
        self.assertNotIn("no agy accounts listed", out)   # same UTC day
        out = self.run_build(now="2026-12-21T09:00:00Z")
        self.assertEqual(out.count("no agy accounts listed"), 1, out)

    def test_exit_5_back_to_planner_is_a_failure_in_the_ledger_never_idle(self):
        self.set_quota("g1", 80, 80); self.set_quota("g2", 80, 80)
        self.add_lane("alpha", runner="build-task", task="T-42")
        self.fake_build(5, status="planner", step="doc", reason="back to the planner: all models exhausted")
        self.run_build()   # waits for the wrapper
        sf = self.t / "state" / "builds" / "alpha.json"
        self.assertEqual(json.loads(sf.read_text())["state"], "failed")   # runs close reads this: "done" with no PR is `idle`
        p = subprocess.run([sys.executable, str(RUNS), "close", "--final"], env=self.env, capture_output=True, text=True)
        rows = [r for r in self.ledger_rows() if r.get("tasks") == ["T-42"] or r.get("routine") == "alpha"]
        res = [r.get("result") for r in rows if r.get("end")]
        self.assertTrue(res and all(x and x.startswith("failed:") for x in res), (res, p.stdout, p.stderr))

    def test_account_limit_is_not_a_crash_and_the_other_account_goes_on(self):
        self.set_quota("g1", 80, 80); self.set_quota("g2", 80, 80)
        self.add_lane("alpha", runner="build-task", task="T-42")
        self.fake_build(6, status="limit", step="build", reason="limit")
        def at(minutes):  # real clock: the wrapper stamps the real end time
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60 * minutes))
        for m in (1, 11):
            self.run_build(now=at(m))
        self.assertEqual([b.split("--user ")[1].split()[0] for b in self.builds()], ["g1", "g2"])
        out = self.run_build(now=at(21))  # both hit their limit: wait, no third start, nothing given up
        self.assertEqual(len(self.builds()), 2, out)
        self.assertEqual([r["result"] for r in self.ledger_rows() if r.get("tasks") == ["T-42"]], ["limit", "limit"])
        self.assertFalse(any(c.startswith("note ") for c in self.tracker_calls()))

    def test_checks_still_running_is_a_wait_that_costs_no_resume(self):
        # T-366: MAX_RESUMES is 2; a crash would be given up at the fourth tick
        self.set_quota("g1", 80, 80); self.set_quota("g2", 80, 80)
        self.add_lane("alpha", runner="build-task", task="T-42")
        self.fake_build(6, status="ci_running", step="review", reason="1 check(s) still running")
        for m in (1, 11, 21, 31, 41):
            self.run_build(now=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60 * m)))
        self.assertEqual(len(self.builds()), 5)
        self.assertEqual({r["result"] for r in self.ledger_rows() if r.get("tasks") == ["T-42"] and r.get("end")}, {"ci_running"})
        self.assertFalse(any(c.startswith("note ") for c in self.tracker_calls()))

    def test_planner_task_is_skipped_until_its_card_changes_and_does_not_block_the_lane(self):
        rows = [{"task": "T-1", "priority": "P0", "type": "feature", "updated": "2026-12-20T09:00:00Z"},
                {"task": "T-2", "priority": "P1", "type": "feature", "updated": "2026-12-20T09:00:00Z", "doc": "docs/T-2.md"},
                {"task": "T-3", "priority": "P2", "type": "feature", "updated": "2026-12-20T09:00:00Z", "doc": "docs/T-3.md"}]
        self.add_lane("alpha", runner="build-task", task="T-1")
        def write():
            (self.t / "next" / "alpha.json").write_text(json.dumps({"next": {"kind": "NEW", "task": "T-1"}, "new": rows, "leftover": []}))
        write()
        (self.t / "bt" / "planner").mkdir(parents=True)
        for t in ("T-1", "T-2"):
            mk = self.t / "bt" / "planner" / f"alpha.{t}"; mk.write_text("x")
            os.utime(mk, (1797760800, 1797760800))  # 2026-12-20T10:00Z
        extra = {"BUILD_TASK_STATE_DIR": str(self.t / "bt")}
        out = self.run_build("--dry-run", now="2026-12-20T10:10:00Z", env_extra=extra)
        self.assertIn("T-1 waits for its planner", out); self.assertIn("T-2 waits for its planner", out); self.assertIn("would start alpha (T-3)", out)
        rows[1]["updated"] = "2026-12-20T23:00:00Z"; write()
        self.assertIn("would start alpha (T-2)", self.run_build("--dry-run", now="2026-12-20T23:10:00Z", env_extra=extra))
        os.utime(self.t / "bt" / "planner" / "alpha.T-2", (1797760830, 1797760830))  # 10:00:30Z
        for answered in ("", "2026-12-20T10:00Z"):   # nothing stamped; stamped earlier in the same minute
            rows[1].update(updated="", answered=answered); write()
            self.assertIn("T-2 waits for its planner", self.run_build("--dry-run", now="2026-12-20T23:10:00Z", env_extra=extra))
        rows[1]["answered"] = "2026-12-20T10:01Z"; write()   # tracker unblock stamps only this
        self.assertIn("would start alpha (T-2)", self.run_build("--dry-run", now="2026-12-20T23:10:00Z", env_extra=extra))

    def test_a_card_claim_keeps_refusing_gives_way_to_the_next(self):
        """T-322: T-318 was started 114 times and refused every time."""
        rows = [{"task": t, "priority": "P1", "type": "feature", "updated": "2026-12-20T09:00:00Z", "doc": f"docs/{t}.md"} for t in ("T-1", "T-2")]
        self.add_lane("alpha", runner="build-task", task="T-1")
        (self.t / "next" / "alpha.json").write_text(json.dumps({"next": {"kind": "NEW", "task": "T-1"}, "new": rows, "leftover": []}))
        def ledger(*results):
            (self.t / "runs.jsonl").write_text("".join(json.dumps({"run": f"r{i}", "routine": "alpha", "tasks": ["T-1"], "account": "agy-1",
                "start": f"2026-12-20T10:{i:02d}:00Z", "end": f"2026-12-20T10:{i:02d}:30Z", "result": r}) + "\n" for i, r in enumerate(results)))
        run = lambda now="2026-12-20T10:30:00Z": self.run_build("--dry-run", now=now)
        ledger("skipped:held", "skipped:held"); self.assertIn("would start alpha (T-1)", run())
        ledger(*["skipped:held"] * 3)
        out = run(); self.assertIn("T-1 refused by claim 3 times", out); self.assertIn("would start alpha (T-2)", out)
        self.assertIn("would start alpha (T-1)", run("2026-12-20T17:00:00Z"), "tried again once the refusals are old")
        ledger("skipped:held", "skipped:held", "done", "skipped:held"); self.assertIn("would start alpha (T-1)", run())

    def test_in_review_leftover_with_a_pr_is_left_to_pr_watch_but_a_requeued_one_resumes(self):
        old = {"task": "T-1", "priority": "P0", "type": "feature", "updated": "2026-12-10T09:00:00Z",
               "doc": "docs/T-1.md", "status": "In review", "pr": "77"}
        new = {"task": "T-2", "priority": "P1", "type": "feature", "updated": "2026-12-20T09:00:00Z", "doc": "docs/T-2.md"}
        self.add_lane("alpha", runner="build-task", task="T-1")
        def write(left):
            (self.t / "next" / "alpha.json").write_text(json.dumps(
                {"next": {"kind": "LEFTOVER", "task": "T-1"}, "new": [new], "leftover": [left]}))
        write(old)
        out = self.run_build("--dry-run", now="2026-12-20T10:10:00Z")
        self.assertIn("alpha: T-1 in review on PR #77; pr-watch owns it", out)
        self.assertIn("would start alpha (T-2)", out)
        self.assertNotIn("would start alpha (T-1)", out)
        write({**old, "status": "Building"})
        self.assertIn("would start alpha (T-1)", self.run_build("--dry-run", now="2026-12-20T10:10:00Z"))

    def test_unreadable_switch_starts_nothing(self):
        self.add_lane("alpha", runner="build-task", task="T-42")
        sw = self.t / "bin" / "broken-switch"
        sw.write_text('#!/bin/bash\n[ "$1" = runner ] && { echo build-task; exit 0; }\nexit 1\n'); sw.chmod(0o755)
        before = self._build_state_snapshot()
        p = subprocess.run([sys.executable, str(BUILD_DISPATCH)], env=dict(self.env, BUILD_DISPATCH_SWITCH=str(sw)), capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.wait_for_builds(before)
        self.assertEqual(self.builds(), [])

    def test_dead_build_resumed_twice_then_stopped_with_note_and_log(self):
        self.add_lane("alpha", runner="build-task", task="T-42")
        (self.t / "build.rc").write_text("1")  # every run dies

        # Tick 1: initial start -> dies
        self.run_build(now="2026-12-20T10:00:00Z")
        self.assertEqual(len(self.builds()), 1)
        # Tick 2: resume #1 -> dies
        self.run_build(now="2026-12-20T10:10:00Z")
        self.assertEqual(len(self.builds()), 2)
        # Tick 3: resume #2 -> dies
        self.run_build(now="2026-12-20T10:20:00Z")
        self.assertEqual(len(self.builds()), 3)
        # Tick 4: already resumed twice -> stops, no 4th start, tracker note + notify --kind log, NO tracker block
        self.run_build(now="2026-12-20T10:30:00Z")
        self.assertEqual(len(self.builds()), 3)
        tcalls = self.tracker_calls()
        self.assertFalse(any(c.startswith("block ") for c in tcalls), tcalls)
        self.assertTrue(any(c.startswith("note T-42 ") and "--project alpha" in c for c in tcalls), tcalls)
        log_msgs = [m for k, m in self.notifications() if k == "log" and "T-42" in m]
        self.assertEqual(len(log_msgs), 1, log_msgs)
        # Tick 5: stays stopped, does not re-start or duplicate note/notify
        self.run_build(now="2026-12-20T10:40:00Z")
        self.assertEqual(len(self.builds()), 3)
        self.assertEqual(len([m for k, m in self.notifications() if k == "log" and "T-42" in m]), 1)

    def test_dead_build_of_a_closed_card_is_dropped_and_the_lane_goes_on(self):
        self.add_lane("alpha", runner="build-task", task="T-42")
        (self.t / "build.rc").write_text("1")
        self.run_build(now="2026-12-20T10:00:00Z")
        (self.t / "show.json").write_text('{"task": "T-42", "status": "Waiting"}')
        nxt = self.t / "next" / "alpha.json"
        nxt.write_text(nxt.read_text().replace("T-42", "T-43"))
        out = self.run_build(now="2026-12-20T10:10:00Z")
        self.assertIn("T-42 is Waiting", out)
        self.assertEqual([b.split()[0] for b in self.builds()], ["T-42", "T-43"])

    def test_live_build_blocks_second_on_same_repo_and_two_per_machine_cap(self):
        self.add_lane("alpha", repo="repo1", code_repo="org/repo1", runner="build-task", task="T-1", prio="P0")
        self.add_lane("alpha-two", repo="repo1", code_repo="org/repo1", runner="build-task", task="T-11", prio="P0")
        self.add_lane("beta", repo="repo2", code_repo="org/repo2", runner="build-task", task="T-2", prio="P1")
        self.add_lane("gamma", repo="repo3", code_repo="org/repo3", runner="build-task", task="T-3", prio="P2")
        (self.t / "build.sleep").write_text("60")

        try:
            # Tick 1: starts alpha (repo1) and beta (repo2); alpha-two shares repo1 so skipped, gamma hits 2/machine cap
            out1 = self.run_build(wait_builds=False)
            started = self.wait_for_lines(self.t / "builds.log", 2)
            self.assertEqual(len(started), 2, out1)
            self.assertTrue(any("--project alpha " in b for b in started), started)
            self.assertTrue(any("--project beta " in b for b in started), started)
            self.assertFalse(any("--project alpha-two " in b for b in started), started)
            self.assertIn("alpha-two", out1)
            self.assertIn("gamma", out1)

            # Tick 2 while alpha & beta are still live: neither gets a second build, gamma still waits.
            # wait_builds=True skips the pre-existing alpha/beta state files from tick 1.
            out2 = self.run_build()
            self.assertEqual(len(self.builds()), 2, out2)
        finally:
            # Clean up sleeping fake build processes and wait for them to exit
            pids = []
            for sf in (self.t / "state" / "builds").glob("*.json"):
                try:
                    pid = json.loads(sf.read_text()).get("pid")
                    if pid:
                        pids.append(pid)
                        os.killpg(os.getpgid(pid), signal.SIGTERM)
                except OSError:
                    pass
            deadline = time.monotonic() + 10.0
            while pids and time.monotonic() < deadline:
                alive = []
                for pid in pids:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        continue
                    except PermissionError:
                        alive.append(pid)
                        continue
                    stat_path = Path(f"/proc/{pid}/stat")
                    if stat_path.is_file():
                        try:
                            after = stat_path.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[-1].split()
                            if after and after[0] == "Z":
                                continue
                        except OSError:
                            continue
                    alive.append(pid)
                pids = alive
                if pids:
                    time.sleep(0.02)

    def test_merged_pr_writes_release_ledger_line_once_and_populates_cost_per_pr(self):
        self.add_lane("alpha", repo="repo1", code_repo="org/repo1", runner="build-task", task=None)
        prices_file = self.t / "prices.json"
        prices_file.write_text(json.dumps({"models": {"test-agy-model": {"in": 2.0, "out": 8.0, "cached": 0.2}}}))
        env = dict(self.env, RUNS_PRICES=str(prices_file))
        # Seed a build step row opened by build-task (harness agy, PR #77)
        p = subprocess.run(
            [str(RUNS), "add", "--step", "build", "--task", "T-77", "--harness", "agy",
             "--model", "test-agy-model", "--project", "alpha", "--pr", "77",
             "--tokens-in", "100000", "--tokens-out", "5000"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        (self.t / "gh.json").write_text(json.dumps({"state": "MERGED", "mergedAt": "2026-12-20T09:50:00Z"}))

        self.run_build()
        self.run_build(now="2026-12-20T10:10:00Z")  # second tick must not duplicate

        rel_rows = [r for r in self.ledger_rows() if r.get("step") == "release" and r.get("verdict") == "pass" and r.get("pr") == 77]
        self.assertEqual(len(rel_rows), 1, self.ledger_rows())

        # Verify runs score --json computes non-empty cost_per_pr
        sc = subprocess.run([str(RUNS), "score", "--json"], env=env, capture_output=True, text=True)
        self.assertEqual(sc.returncode, 0, sc.stderr)
        scores = json.loads(sc.stdout)
        build_score = next((s for s in scores if s["step"] == "build" and s["harness"] == "agy"), None)
        self.assertIsNotNone(build_score, scores)
        self.assertIsNotNone(build_score["cost_per_pr"], build_score)

    def test_dry_run_starts_nothing_and_writes_nothing(self):
        self.add_lane("alpha", runner="build-task", task="T-10")
        out = self.run_build("--dry-run", wait_builds=False)
        self.assertIn("would start alpha (T-10) on g1", out)
        self.assertEqual(self.builds(), [])
        self.assertEqual(self.ledger_rows(), [])

    def test_setup_isolates_host_planner_marker_and_agy_account(self):
        fake_home = self.t / "outer-home"
        marker = fake_home / ".local" / "state" / "build-task" / "planner" / "alpha.T-10"
        marker.parent.mkdir(parents=True)
        marker.write_text("sent back\n")
        future = time.time() + 3600
        os.utime(marker, (future, future))

        fake_bin = self.t / "outer-bin"
        fake_bin.mkdir()
        fake_accounts = fake_bin / "agent-accounts"
        fake_accounts.write_text("#!/bin/bash\necho host-agy\n")
        fake_accounts.chmod(0o755)

        outer_env = {
            "HOME": str(fake_home),
            "AGENT_ACCOUNTS_BIN": str(fake_accounts),
            "CLAUDE_PROFILES": "host-agy:agy",
        }
        old_env = os.environ.copy()
        try:
            os.environ.pop("BUILD_TASK_STATE_DIR", None)
            os.environ.update(outer_env)
            case = BuildDispatchTests("test_dry_run_starts_nothing_and_writes_nothing")
            case.setUp()
            try:
                case.add_lane("alpha", runner="build-task", task="T-10")
                out = case.run_build("--dry-run", wait_builds=False)
                self.assertNotIn("waits for its planner", out)
                self.assertNotIn("host-agy", out)
                self.assertIn("would start alpha (T-10) on g1", out)
            finally:
                case.doCleanups()
        finally:
            os.environ.clear()
            os.environ.update(old_env)

    def test_explicit_missing_agent_accounts_bin_does_not_fall_back_to_host(self):
        self.add_lane("alpha", runner="build-task", task="T-10")
        missing = self.t / "no-such-agent-accounts"
        fake_path_dir = self.t / "path-bin"
        fake_path_dir.mkdir()
        path_accounts = fake_path_dir / "agent-accounts"
        path_accounts.write_text("#!/bin/bash\necho path-agy\n")
        path_accounts.chmod(0o755)
        env = dict(
            self.env,
            AGENT_ACCOUNTS_BIN=str(missing),
            PATH=f"{fake_path_dir}:{self.env.get('PATH', '')}",
        )
        p = subprocess.run(
            [sys.executable, str(BUILD_DISPATCH), "--dry-run"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("agent-accounts missing", p.stderr)
        self.assertNotIn("on g1", p.stdout)
        self.assertNotIn("on path-agy", p.stdout)

    def _dead_lane(self, name, log_text=None, **extra):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()  # reaped: its pid is gone
        builds_dir = self.t / "state" / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        log = self.t / "logs" / f"{name}.log"
        if log_text is not None:
            log.write_text(log_text)
        run = f"run{name}"
        (builds_dir / f"{name}.json").write_text(json.dumps(dict(
            lane=name, project=name, repo=f"org/{name}", task="T-10", user="g1", run=run,
            log=str(log), status="running", pid=child.pid, **extra)))
        with (self.t / "runs.jsonl").open("a") as f:
            f.write(json.dumps({"run": run, "start": "2026-12-20T09:00:00Z", "end": None,
                                "routine": name, "result": None}) + "\n")
        return run

    def _ledger_why(self, run):
        for ln in (self.t / "runs.jsonl").read_text().splitlines():
            r = json.loads(ln)
            if r.get("run") == run:
                return r.get("result"), r.get("why")

    def test_dead_lane_ledger_detail_says_why_it_died(self):
        for n in ("alpha", "beta", "gamma", "delta"):
            self.add_lane(n, runner="build-task", task=None)
        tb = "noise\nTraceback (most recent call last):\n  File \"x\", line 1\nKeyError: 'boom'\n\n"
        r1 = self._dead_lane("alpha", tb)
        r2 = self._dead_lane("beta", "build-task: exited 2\n")
        r3 = self._dead_lane("gamma", None)
        r4 = self._dead_lane("delta", "x\n", exit_code=-9)
        self.run_build()
        res, why = self._ledger_why(r1)
        self.assertEqual(res, "failed:died")
        self.assertEqual(why, "process died: KeyError: 'boom'")
        self.assertEqual(self._ledger_why(r2)[1], "process died: build-task: exited 2")
        self.assertEqual(self._ledger_why(r3)[1], "process died: no log")
        self.assertEqual(self._ledger_why(r4)[1], "process died: exited -9")

    def test_run_build_does_not_wait_on_preseeded_running_state_file(self):
        builds_dir = self.t / "state" / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        pre = builds_dir / "pre.json"
        pre.write_text(json.dumps({
            "lane": "pre",
            "project": "pre",
            "repo": "org/pre",
            "task": "T-99",
            "user": "g2",
            "run": "preseed1",
            "status": "running",
            "pid": os.getpid(),
        }))
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task="T-10")
        t0 = time.monotonic()
        self.run_build()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 5.0, f"run_build waited on pre-seeded running build ({elapsed:.2f}s)")
        self.assertEqual(json.loads(pre.read_text())["status"], "running")
        self.assertEqual(json.loads((builds_dir / "alpha.json").read_text())["status"], "done")
        self.assertEqual(self.builds(), ["T-10 --project alpha --user g1"])

    def test_close_path_sets_merged_prs_and_tokens_from_state_file(self):
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task=None)
        builds_dir = self.t / "state" / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        run_id = "merge001"
        pr_url = "https://github.com/org/alpha/pull/42"
        (self.t / "runs.jsonl").write_text(json.dumps({
            "run": run_id, "start": "2026-12-20T09:00:00Z", "end": None,
            "routine": "alpha", "project": "alpha", "tasks": ["T-10"],
            "account": "g1", "harness": "agy", "model": None,
            "tokens_in": None, "tokens_out": None, "result": None,
            "prs": [], "why": None,
            "state_file": str(builds_dir / "alpha.json"),
        }) + "\n")
        (builds_dir / "alpha.json").write_text(json.dumps({
            "lane": "alpha", "project": "alpha", "repo": "org/alpha",
            "task": "T-10", "user": "g1", "run": run_id,
            "status": "done", "state": "done", "result": "done",
            "step": "handover", "pr": 42, "prs": [pr_url],
            "tokens_in": 12000, "tokens_out": 850, "model": "gemini-2.5-pro",
            "ended_at": "2026-12-20T09:20:00Z",
        }))
        (self.t / "gh.json").write_text(json.dumps({"state": "MERGED", "mergedAt": "2026-12-20T09:25:00Z"}))
        self.run_build()
        rows = [r for r in self.ledger_rows() if r.get("run") == run_id]
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertEqual(row["result"], "merged")
        self.assertEqual(row["prs"], [pr_url])
        self.assertEqual(row["tokens_in"], 12000)
        self.assertEqual(row["tokens_out"], 850)
        self.assertEqual(row["model"], "gemini-2.5-pro")

    def test_close_path_sums_step_row_tokens_and_handles_open_pr_and_empty_agy(self):
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task=None)
        self.add_lane("beta", repo="beta", code_repo="org/beta", runner="build-task", task=None)
        builds_dir = self.t / "state" / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        seed = [
            # alpha: claude run whose tokens live in step rows (build + review), PR open
            {"run": "step001", "start": "2026-12-20T09:00:00Z", "end": None,
             "routine": "alpha", "project": "repo-a", "tasks": ["T-11"],
             "account": "alt", "harness": "claude", "model": None,
             "tokens_in": None, "tokens_out": None, "result": None,
             "prs": [], "why": None, "state_file": str(builds_dir / "alpha.json")},
            {"run": "sb1", "start": "2026-12-20T09:05:00Z", "end": "2026-12-20T09:05:00Z",
             "project": "alpha", "task": "T-11", "step": "build", "harness": "claude",
             "model": "claude-sonnet-4-5", "tokens_in": 10000, "tokens_out": 500, "tokens_cached": 4000,
             "tokens_cache_write": 2000, "tokens_cache_write_5m": 500},
            {"run": "sr1", "start": "2026-12-20T09:12:00Z", "end": "2026-12-20T09:12:00Z",
             "project": "alpha", "task": "T-11", "step": "review", "harness": "agy",
             "model": "gemini-2.5-pro", "tokens_in": 3000, "tokens_out": 200, "tokens_cached": 1000},
            # beta: agy run with no usage data and a PR -> tokens_in stays null, result pr-open
            {"run": "agy001", "start": "2026-12-20T09:00:00Z", "end": None,
             "routine": "beta", "project": "repo-b", "tasks": ["T-12"],
             "account": "g1", "harness": "agy", "model": None,
             "tokens_in": None, "tokens_out": None, "result": None,
             "prs": [], "why": None, "state_file": str(builds_dir / "beta.json")},
            # unrelated earlier step row on alpha T-11 must NOT be summed
            {"run": "old1", "start": "2026-12-20T07:00:00Z", "end": "2026-12-20T07:00:00Z",
             "project": "alpha", "task": "T-11", "step": "build", "harness": "claude",
             "model": "old-model", "tokens_in": 99999, "tokens_out": 9999},
        ]
        (self.t / "runs.jsonl").write_text("\n".join(json.dumps(r) for r in seed) + "\n")
        log_a = self.t / "logs" / "alpha-T-11.log"
        log_a.write_text(json.dumps({"task": "T-11", "status": "pass", "step": "handover", "pr": 55, "reason": "handed to pr-watch #55"}) + "\n")
        (builds_dir / "alpha.json").write_text(json.dumps({
            "lane": "alpha", "project": "alpha", "repo": "org/alpha",
            "task": "T-11", "user": "alt", "run": "step001", "log": str(log_a),
            "status": "done", "state": "done", "result": "done",
            "ended_at": "2026-12-20T09:20:00Z",
        }))
        (builds_dir / "beta.json").write_text(json.dumps({
            "lane": "beta", "project": "beta", "repo": "org/beta",
            "task": "T-12", "user": "g1", "run": "agy001",
            "status": "done", "state": "done", "result": "done",
            "pr": 56, "ended_at": "2026-12-20T09:10:00Z",
        }))
        (self.t / "gh.json").write_text(json.dumps({"state": "OPEN"}))
        self.run_build()
        by_run = {r["run"]: r for r in self.ledger_rows()}
        a = by_run["step001"]
        self.assertEqual(a["result"], "pr-open")
        self.assertEqual(a["prs"], ["https://github.com/org/alpha/pull/55"])
        self.assertEqual(a["tokens_in"], 13000)
        self.assertEqual(a["tokens_out"], 700)
        self.assertEqual(a["tokens_cached"], 5000)
        self.assertEqual(a["tokens_cache_write"], 2000)
        self.assertEqual(a["tokens_cache_write_5m"], 500)
        self.assertEqual(a["model"], "claude-sonnet-4-5")
        b = by_run["agy001"]
        self.assertEqual(b["result"], "pr-open")
        self.assertEqual(b["prs"], ["https://github.com/org/beta/pull/56"])
        self.assertIsNone(b["tokens_in"])
        # PR #55 merges on the next tick -> pr-open upgrades to merged
        (self.t / "gh.json").write_text(json.dumps({"state": "MERGED", "mergedAt": "2026-12-20T10:05:00Z"}))
        self.run_build(now="2026-12-20T10:10:00Z")
        by_run = {r["run"]: r for r in self.ledger_rows()}
        self.assertEqual(by_run["step001"]["result"], "merged")
        self.assertEqual(by_run["agy001"]["result"], "merged")

    def test_already_handed_over_redispatch_leaves_single_ledger_row(self):
        self.set_quota("g1", 80, 80)
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task="T-28")
        self.fake_build(0, task="T-28", status="pass", step="handover", pr=28, model="gemini-2.5-pro", reason="already handed over")
        (self.t / "gh.json").write_text(json.dumps({"state": "OPEN"}))
        self.run_build(now="2026-12-20T10:00:00Z")
        self.run_build(now="2026-12-20T10:10:00Z")
        self.run_build(now="2026-12-20T10:20:00Z")
        rows = [r for r in self.ledger_rows() if not r.get("step") and r.get("routine") == "alpha"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["result"], "pr-open")
        self.assertEqual(rows[0]["prs"], ["https://github.com/org/alpha/pull/28"])
        self.assertEqual(rows[0]["tasks"], ["T-28"])

    def test_handover_followed_by_real_rebuild_still_records_new_build_attempt(self):
        self.set_quota("g1", 80, 80)
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task="T-29")
        self.fake_build(0, task="T-29", status="pass", step="handover", pr=29, model="gemini-2.5-pro", reason="handed to pr-watch #29")
        (self.t / "gh.json").write_text(json.dumps({"state": "OPEN"}))
        self.run_build(now="2026-12-20T10:00:00Z")
        # Next tick: real rebuild opened a new PR (#30)
        self.fake_build(0, task="T-29", status="pass", step="handover", pr=30, model="gemini-2.5-pro", reason="handed to pr-watch #30")
        self.run_build(now="2026-12-20T10:10:00Z")
        self.run_build(now="2026-12-20T10:20:00Z")
        rows = [r for r in self.ledger_rows() if not r.get("step") and r.get("routine") == "alpha"]
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual([r["prs"] for r in rows], [
            ["https://github.com/org/alpha/pull/29"],
            ["https://github.com/org/alpha/pull/30"],
        ])

    def test_already_handed_over_preseeded_state_leaves_single_ledger_row(self):
        self.set_quota("g1", 80, 80)
        self.add_lane("alpha", repo="alpha", code_repo="org/alpha", runner="build-task", task="T-31")
        builds_dir = self.t / "state" / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        (self.t / "runs.jsonl").write_text(json.dumps({
            "run": "pre31", "start": "2026-12-20T09:50:00Z", "end": None,
            "routine": "alpha", "project": "alpha", "tasks": ["T-31"],
            "account": "g1", "harness": "agy", "model": None,
            "tokens_in": None, "tokens_out": None, "result": None,
            "prs": [], "why": None, "state_file": str(builds_dir / "alpha.json"),
        }) + "\n")
        (builds_dir / "alpha.json").write_text(json.dumps({
            "lane": "alpha", "project": "alpha", "repo": "org/alpha",
            "task": "T-31", "user": "g1", "run": "pre31",
            "status": "done", "state": "done", "result": "done",
            "step": "handover", "pr": 31, "reason": "already handed over",
            "already_handed_over": True, "ended_at": "2026-12-20T09:55:00Z",
        }))
        self.fake_build(0, task="T-31", status="pass", step="handover", pr=31, reason="already handed over")
        (self.t / "gh.json").write_text(json.dumps({"state": "OPEN"}))
        self.run_build(now="2026-12-20T10:00:00Z")
        self.run_build(now="2026-12-20T10:10:00Z")
        rows = [r for r in self.ledger_rows() if not r.get("step") and r.get("routine") == "alpha"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["run"], "pre31")
        self.assertEqual(rows[0]["result"], "pr-open")
        self.assertEqual(rows[0]["prs"], ["https://github.com/org/alpha/pull/31"])


if __name__ == "__main__":
    unittest.main()
