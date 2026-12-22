#!/usr/bin/env python3
"""routines/bin/lane-gate against a fake ledger, tracker, gh and runs. No network, no model.
Usage: python3 routines/tests/test_lane_gate.py"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parent.parent / "bin" / "lane-gate"
END = "2026-12-20T10:00:00Z"


class LaneGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        for d in ("bin", "conf", "state", "home"):
            (t / d).mkdir()
        (t / "bin" / "tracker").write_text('#!/bin/bash\n[ -z "${FAKE_TRACKER_RC:-}" ] || exit "$FAKE_TRACKER_RC"\ncat "$FAKE/next.json"\n')
        # fake gh: run list / run view / api annotations from files
        (t / "bin" / "gh").write_text(
            '#!/bin/bash\n[ -z "${FAKE_GH_RC:-}" ] || exit "$FAKE_GH_RC"\n'
            'case "$1 $2" in "run list") cat "$FAKE/gh-list.json";; "run view") cat "$FAKE/gh-view.json";; "api repos/o/code/check-runs/7/annotations") cat "$FAKE/gh-ann.json";; *) exit 1;; esac\n')
        (t / "bin" / "runs").write_text('#!/bin/bash\necho "$*" >>"$FAKE/runs.log"\n')
        for f in ("tracker", "gh", "runs"):
            (t / "bin" / f).chmod(0o755)
        (t / "next.json").write_text(json.dumps({"next": {"kind": "NONE"}, "new": [], "leftover": [], "blocked": []}))
        (t / "gh-list.json").write_text(json.dumps([{"databaseId": 5, "conclusion": "failure", "status": "completed"}]))
        (t / "gh-view.json").write_text(json.dumps({"jobs": [{"databaseId": 7, "steps": []}]}))
        (t / "gh-ann.json").write_text(json.dumps([{"message": "The job was not started because recent account payments have failed or your spending limit needs to be increased."}]))
        (t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nPROFILE=main,alt\nDISPATCH=1\n")
        os.utime(t / "conf" / "alpha.conf", (1797000000, 1797000000))   # long before END
        self.env = dict(os.environ, FAKE=str(t), LANE_GATE_CONF_DIR=str(t / "conf"), LANE_GATE_STATE=str(t / "state"),
                        LANE_GATE_TRACKER=str(t / "bin" / "tracker"), LANE_GATE_GH=str(t / "bin" / "gh"), LANE_GATE_RUNS=str(t / "bin" / "runs"),
                        LANE_GATE_HOME=str(t / "home"), RUNS_FILE=str(t / "runs.jsonl"), LANE_GATE_NOW="2026-12-20T12:00:00Z")
        self.ledger()

    def ledger(self, *rows):
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def blocked(self, why, result="blocked:access", end=END, routine="alpha"):
        return {"routine": routine, "run": "r1", "start": "2026-12-20T09:00:00Z", "end": end, "result": result, "why": why}

    def gate(self, lane="alpha", now=None, **env):
        e = dict(self.env, **env)
        if now:
            e["LANE_GATE_NOW"] = now
        return subprocess.run([str(GATE), lane], env=e, capture_output=True, text=True)

    def ledger_log(self):
        p = self.t / "runs.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_no_run_or_not_blocked_runs(self):
        self.assertEqual(self.gate().returncode, 0)
        for res in ("done", "failed:error", "idle", "merged", "blocked:limit", "blocked:merge-path", "blocked:github",
                    "blocked:disk", "blocked:quota", "blocked:no-account", "blocked:account-expired", "blocked:auth", "blocked:build-died"):
            self.ledger(self.blocked("GitHub Actions billing", result=res))
            self.assertEqual(self.gate().returncode, 0, res)

    def test_dispatcher_blocked_rows_are_ignored_in_last_ended(self):
        """0-token build-dispatch rows (quota/disk/auth/build-died) do not mask the lane's real last run."""
        for res in ("blocked:disk", "blocked:quota", "blocked:no-account", "blocked:account-expired", "blocked:auth", "blocked:build-died"):
            with self.subTest(res=res):
                self.ledger(
                    {"routine": "alpha", "run": "r0", "start": "2026-12-20T08:00:00Z", "end": "2026-12-20T08:30:00Z", "result": "done"},
                    self.blocked("g1: quota low (weekly=80%, five_hour=5%)", result=res, end="2026-12-20T10:00:00Z"),
                )
                self.assertEqual(self.gate().returncode, 0, res)
        # If the real prior run WAS blocked on an outside blocker, a later blocked:quota row does not hide it either.
        self.ledger(
            self.blocked("GitHub Actions billing", result="blocked:access", end="2026-12-20T09:00:00Z"),
            self.blocked("g1: quota low", result="blocked:quota", end="2026-12-20T10:00:00Z"),
        )
        self.assertEqual(self.gate().returncode, 10)

    def test_billing_still_there_skips_with_one_ledger_line_and_clears(self):
        self.ledger(self.blocked("CI cannot run: GitHub Actions billing / spending limit"))
        p = self.gate()
        self.assertEqual(p.returncode, 10, p.stderr + p.stdout)
        self.assertIn("billing", p.stdout)
        self.assertEqual(self.gate(now="2026-12-20T12:10:00Z").returncode, 10)
        log = self.ledger_log()
        self.assertEqual(len(log), 1, log)   # one ledger line, not one per tick
        self.assertIn("--result skipped:gate", log[0])
        (self.t / "gh-view.json").write_text(json.dumps({"jobs": [{"databaseId": 7, "steps": [{"name": "checkout"}]}]}))
        self.assertEqual(self.gate().returncode, 0)   # Actions started its steps: cleared

    def test_skip_rows_are_not_a_run_and_other_day_logs_again(self):
        self.ledger(self.blocked("spending limit"), {"routine": "alpha", "run": "r2", "start": "2026-12-20T11:00:00Z", "end": "2026-12-20T11:00:00Z",
                                                   "result": "skipped:gate", "why": "lane-gate: x"})
        self.assertEqual(self.gate().returncode, 10)
        self.assertEqual(self.gate(now="2026-12-21T09:00:00Z").returncode, 10)
        self.assertEqual(len(self.ledger_log()), 2)

    def test_new_tracker_input_always_runs(self):
        self.ledger(self.blocked("spending limit"))
        self.assertEqual(self.gate().returncode, 10)
        (self.t / "next.json").write_text(json.dumps({"next": {"kind": "NEW", "task": "T-9"}, "new": [{"task": "T-9", "updated": "2026-12-20T11:00:00Z"}]}))
        self.assertEqual(self.gate().returncode, 0, "a row added or changed after the run ended")
        (self.t / "next.json").write_text(json.dumps({"next": {"kind": "NONE"}, "blocked": [{"task": "T-3", "updated": "2026-12-20T11:30Z"}]}))
        self.assertEqual(self.gate().returncode, 0, "a blocked row changed")

    def test_ready_set_change_runs(self):
        self.ledger(self.blocked("spending limit"))
        (self.t / "next.json").write_text(json.dumps({"new": [{"task": "T-1", "updated": "2026-12-19T00:00:00Z"}]}))
        self.assertEqual(self.gate().returncode, 10)
        (self.t / "next.json").write_text(json.dumps({"new": [{"task": "T-1", "updated": "2026-12-19T00:00:00Z"}, {"task": "T-2", "updated": "2026-12-19T00:00:00Z"}]}))
        self.assertEqual(self.gate().returncode, 0, "a row was unblocked or added")

    def test_let_through_every_24_hours(self):
        self.ledger(self.blocked("spending limit"))
        self.assertEqual(self.gate(now="2026-12-21T09:59:00Z").returncode, 10)
        self.assertEqual(self.gate(now="2026-12-21T10:01:00Z").returncode, 0, "24 h since the run ended")
        self.assertEqual(self.gate(now="2026-12-21T12:00:00Z").returncode, 10, "the let-through restarts the 24 h")
        self.assertEqual(self.gate(now="2026-12-22T10:02:00Z").returncode, 0)

    def test_required_file_missing_skips_present_runs(self):
        self.ledger(self.blocked("needs /etc/lane/secret.env on the box", result="blocked:needs-you"))
        self.assertEqual(self.gate().returncode, 10)
        f = self.t / "home" / "x"
        self.ledger(self.blocked("needs ~/x to exist", result="blocked:needs-you"))
        self.assertEqual(self.gate().returncode, 10)
        f.write_text("k")
        self.assertEqual(self.gate().returncode, 0)
        self.ledger(self.blocked("needs a token", result="blocked:needs-you"))
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nGATE_FILES=\"~/gone\"\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.assertEqual(self.gate().returncode, 10)

    def test_account_sign_in(self):
        self.ledger(self.blocked("run /login", result="blocked:login"),
                    {"routine": "account-check", "account": "main", "start": "2026-12-20T09:30:00Z", "end": "2026-12-20T09:30:00Z", "result": "failed:auth"},
                    {"routine": "account-check", "account": "alt", "start": "2026-12-20T09:30:00Z", "end": "2026-12-20T09:30:00Z", "result": "failed:auth"})
        self.assertEqual(self.gate().returncode, 10)
        self.ledger(self.blocked("run /login", result="blocked:login"),
                    {"routine": "account-check", "account": "main", "start": "x", "end": "2026-12-20T09:30:00Z", "result": "failed:auth"},
                    {"routine": "account-check", "account": "alt", "start": "x", "end": "2026-12-20T11:30:00Z", "result": "done"})
        self.assertEqual(self.gate().returncode, 0)
        self.ledger(self.blocked("run /login", result="blocked:login"))
        self.assertEqual(self.gate().returncode, 0, "no account-check answer: run")

    def test_staging_hours(self):
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nSTAGING_HOURS=\"Mon-Fri 09:00-18:00 Asia/Kolkata\"\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger(self.blocked("staging is down", result="blocked:needs-you"))
        self.assertEqual(self.gate(now="2026-12-20T20:30:00Z").returncode, 10, "Sunday 02:00 IST, outside")
        self.assertEqual(self.gate(now="2026-12-21T05:00:00Z").returncode, 0, "Monday 10:30 IST, inside")

    def test_no_cheap_test_skips_until_the_lane_changes(self):
        self.ledger(self.blocked("waiting for the founder to pick a vendor", result="blocked:approval"))
        self.assertEqual(self.gate().returncode, 10)
        os.utime(self.t / "conf" / "alpha.conf", (1797000000 + 10 ** 9, 1797000000 + 10 ** 9))   # conf edited after the run
        self.assertEqual(self.gate().returncode, 0)

    def test_errors_run_the_lane(self):
        self.ledger(self.blocked("spending limit"))
        self.assertEqual(self.gate(FAKE_TRACKER_RC="1").returncode, 0, "tracker unreadable")
        self.assertEqual(self.gate(FAKE_GH_RC="1").returncode, 0, "gh failing")
        self.assertEqual(self.gate(LANE_GATE_TRACKER=str(self.t / "nope")).returncode, 0)

    def test_usage(self):
        self.assertEqual(subprocess.run([str(GATE)], env=self.env, capture_output=True).returncode, 64)
        self.assertEqual(self.gate("Bad Lane").returncode, 64)

    def test_dry_run_writes_nothing(self):
        self.ledger(self.blocked("spending limit"))
        p = subprocess.run([str(GATE), "--dry-run", "alpha"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 10)
        self.assertEqual(self.ledger_log(), [])
        self.assertFalse((self.t / "state" / "alpha.json").exists())
        (self.t / "next.json").write_text(json.dumps({"next": {"kind": "LEFTOVER", "task": "T-1"},
                                                      "leftover": [{"task": "T-1", "updated": "2026-12-20T11:00:00Z"}]}))
        p = subprocess.run([str(GATE), "--dry-run", "alpha"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertFalse((self.t / "state" / "alpha.json").exists())

    def test_answered_timestamp_counts_as_new_tracker_input(self):
        self.ledger(self.blocked("spending limit"))
        (self.t / "next.json").write_text(json.dumps({"next": {"kind": "LEFTOVER", "task": "T-1"},
                                                      "leftover": [{"task": "T-1", "updated": "", "answered": "2026-12-20T09:00:00Z"}]}))
        self.assertEqual(self.gate().returncode, 10)
        (self.t / "next.json").write_text(json.dumps({"next": {"kind": "LEFTOVER", "task": "T-1"},
                                                      "leftover": [{"task": "T-1", "updated": "", "answered": "2026-12-20T11:00:00Z"}]}))
        self.assertEqual(self.gate().returncode, 0)

    def test_required_file_strips_trailing_period(self):
        f = self.t / "home" / "creds"
        self.ledger(self.blocked("needs ~/creds.", result="blocked:needs-you"))
        self.assertEqual(self.gate().returncode, 10)
        f.write_text("ok")
        self.assertEqual(self.gate().returncode, 0)

    def test_account_check_compares_parsed_timestamps(self):
        self.ledger(self.blocked("run /login", result="blocked:login"),
                    {"routine": "account-check", "account": "main", "start": "x", "end": "2026-12-20T10:00:00Z", "result": "failed:auth"},
                    {"routine": "account-check", "account": "main", "start": "x", "end": "2026-12-20T09:30:00-05:00", "result": "done"},
                    {"routine": "account-check", "account": "alt", "start": "x", "end": "2026-12-20T10:00:00Z", "result": "failed:auth"})
        self.assertEqual(self.gate().returncode, 0)

    def test_account_sign_in_fails_open_when_a_profile_has_no_check(self):
        """If PROFILE=main,alt and only main has failed:auth while alt has no account-check row, fail open."""
        self.ledger(self.blocked("run /login", result="blocked:login"),
                    {"routine": "account-check", "account": "main", "start": "x", "end": "2026-12-20T09:30:00Z", "result": "failed:auth"})
        self.assertEqual(self.gate().returncode, 0)

    def test_urls_in_why_are_not_treated_as_missing_files(self):
        f = self.t / "home" / "creds"
        self.ledger(self.blocked("missing ~/creds — see https://docs.example.com/setup", result="blocked:needs-you"))
        self.assertEqual(self.gate().returncode, 10)
        f.write_text("secret")
        self.assertEqual(self.gate().returncode, 0, "cleared file blocker must not be held by URL path")
        # Non-file blocker containing a URL still falls back to conf mtime rather than treating the URL as a missing file.
        self.ledger(self.blocked("waiting on vendor — see https://docs.example.com/setup/pricing", result="blocked:approval"))
        self.assertEqual(self.gate().returncode, 10)
        os.utime(self.t / "conf" / "alpha.conf", (1797000000 + 10 ** 9, 1797000000 + 10 ** 9))
        self.assertEqual(self.gate().returncode, 0)

    def test_ready_state_is_scoped_to_each_blocked_run(self):
        """Stale ready list from an earlier blocked run must not falsely trigger new_input on a later blocked run."""
        self.ledger({**self.blocked("spending limit", end="2026-12-20T10:00:00Z"), "run": "r1"})
        (self.t / "next.json").write_text(json.dumps({"new": [{"task": "T-1", "updated": "2026-12-19T00:00:00Z"}]}))
        self.assertEqual(self.gate(now="2026-12-20T10:10:00Z").returncode, 10)
        # Lane later finishes T-1 (done), then days later hits the same blocker on T-2.
        self.ledger(
            {**self.blocked("spending limit", end="2026-12-20T10:00:00Z"), "run": "r1"},
            {"routine": "alpha", "run": "r2", "start": "2026-12-20T11:00:00Z", "end": "2026-12-20T11:30:00Z", "result": "done"},
        )
        self.assertEqual(self.gate(now="2026-12-20T11:40:00Z").returncode, 0)
        self.ledger(
            {**self.blocked("spending limit", end="2026-12-20T10:00:00Z"), "run": "r1"},
            {"routine": "alpha", "run": "r2", "start": "2026-12-20T11:00:00Z", "end": "2026-12-20T11:30:00Z", "result": "done"},
            {**self.blocked("spending limit", end="2026-12-22T10:00:00Z"), "run": "r3"},
        )
        (self.t / "next.json").write_text(json.dumps({"new": [{"task": "T-2", "updated": "2026-12-21T00:00:00Z"}]}))
        self.assertEqual(self.gate(now="2026-12-22T10:10:00Z").returncode, 10, "new blocked run on T-2 should skip, not compare against r1's T-1")

    def test_ledger_write_failure_retries_next_tick(self):
        self.ledger(self.blocked("spending limit"))
        (self.t / "bin" / "runs").write_text('#!/bin/bash\necho "$*" >>"$FAKE/runs.log"\nexit "${FAKE_RUNS_RC:-0}"\n')
        (self.t / "bin" / "runs").chmod(0o755)
        self.assertEqual(self.gate(FAKE_RUNS_RC="1").returncode, 10)
        self.assertEqual(self.gate(FAKE_RUNS_RC="0").returncode, 10)
        self.assertEqual(len(self.ledger_log()), 2)
        self.assertEqual(self.gate(FAKE_RUNS_RC="0").returncode, 10)
        self.assertEqual(len(self.ledger_log()), 2)

    def test_agy_lane_login_blocker_does_not_check_claude_accounts(self):
        claude_dead = [
            {"routine": "account-check", "account": a, "start": "x", "end": "2026-12-20T09:30:00Z", "result": "failed:auth"}
            for a in ("main", "alt", "alt2")
        ]
        # No PROFILE in conf, last run ran on agy harness: Claude account-check rows must not skip the lane.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nDISPATCH=1\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger({**self.blocked("oauth expired", result="blocked:login"), "harness": "agy", "account": "g1"}, *claude_dead)
        self.assertEqual(self.gate().returncode, 0, "agy harness row must not be skipped by Claude account-check")

        # Even if conf still has PROFILE=main,alt from before migration, an agy harness run fails open on login.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nPROFILE=main,alt\nRUNNER=build-task\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.assertEqual(self.gate().returncode, 0)

        # RUNNER=build-task in conf without PROFILE and without harness field on the ledger row also fails open.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nRUNNER=build-task\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger(self.blocked("oauth expired", result="blocked:login"), *claude_dead)
        self.assertEqual(self.gate().returncode, 0)

        # Caller-provided LANE_GATE_HARNESS=agy fails open even when neither conf nor ledger names agy.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nPROFILE=main,alt\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger(self.blocked("oauth expired", result="blocked:login"), *claude_dead)
        self.assertEqual(self.gate(LANE_GATE_HARNESS="agy").returncode, 0)

        # Non-Claude account on ledger row without PROFILE/RUNNER/harness must not default to main,alt,alt2.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger({**self.blocked("oauth expired", result="blocked:login"), "account": "g1"}, *claude_dead)
        self.assertEqual(self.gate().returncode, 0)

        # Contrast: a plain Claude lane without PROFILE still skips when main, alt, alt2 all failed:auth.
        self.ledger(self.blocked("oauth expired", result="blocked:login"), *claude_dead)
        self.assertEqual(self.gate().returncode, 10)

        # Contrast: a build-task lane that fell back to Claude (harness=claude) still checks Claude accounts.
        (self.t / "conf" / "alpha.conf").write_text("REPO=alpha\nCODE_REPO=o/code\nRUNNER=build-task\n")
        os.utime(self.t / "conf" / "alpha.conf", (1797000000, 1797000000))
        self.ledger({**self.blocked("oauth expired", result="blocked:login"), "harness": "claude", "account": "main"}, *claude_dead)
        self.assertEqual(self.gate(LANE_GATE_HARNESS="claude").returncode, 10)

        # Contrast: an agy lane with a non-login blocker (billing) still skips as before.
        self.ledger({**self.blocked("GitHub Actions billing / spending limit"), "harness": "agy", "account": "g1"}, *claude_dead)
        self.assertEqual(self.gate(LANE_GATE_HARNESS="agy").returncode, 10)


if __name__ == "__main__":
    unittest.main()
