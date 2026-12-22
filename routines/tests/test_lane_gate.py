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
        for res in ("done", "failed:error", "idle", "merged", "blocked:limit", "blocked:merge-path", "blocked:github"):
            self.ledger(self.blocked("GitHub Actions billing", result=res))
            self.assertEqual(self.gate().returncode, 0, res)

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


if __name__ == "__main__":
    unittest.main()
