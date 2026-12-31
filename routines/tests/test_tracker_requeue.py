#!/usr/bin/env python3
"""T-239: `tracker requeue T-n --note TEXT` puts a row with no live holder back in the queue as a leftover on its branch.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_requeue.py
"""
import importlib.machinery
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time
import unittest
from unittest import mock

from test_tracker_audit import HEADER, TRACKER, AuditSandbox, ago, row, writef

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin")
BUILD_DISPATCH = os.path.join(BIN, "build-dispatch")
PR_WATCH = os.path.join(BIN, "pr-watch")
SHA = "0123456789abcdef0123456789abcdef01234567"
OUTAGE = "The job was not started because recent account payments have failed or your spending limit needs to be increased."
RED = [{"__typename": "CheckRun", "name": "test", "workflowName": "test", "status": "COMPLETED", "conclusion": "FAILURE",
        "detailsUrl": "https://github.com/acme/app/actions/runs/77/job/1"}]

NOTE = "Fix red check test on 0123456: FAILED tests/test_x.py::test_y"


class TestRequeue(AuditSandbox):
    def requeue(self, task="T-239", note=NOTE):
        return self.run_tracker("requeue", task, "--note", note, "--project", "proj-a")

    def test_01_stale_row_becomes_a_leftover_with_the_note(self):
        self.put_csv([row("T-239", status="In review", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", PR="#7", Updated=ago(10))])
        r = self.requeue()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()["T-239"]
        self.assertEqual((got["Status"], got["Holder"], got["Updated"], got["Branch"], got["PR"]), ("Building", "", "", "feat/t239-x", "#7"))
        self.assertIn(NOTE, got["Notes"])
        self.assertIn("feat/t239-x", r.stdout)

    def test_02_holderless_leftover_is_accepted(self):
        self.put_csv([row("T-239", status="Building", Branch="feat/t239-x")])
        self.assertEqual(self.requeue().returncode, 0)

    def test_03_live_holder_inside_the_lease_is_refused(self):
        self.put_csv([row("T-239", status="Building", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", Updated=ago(1))])
        before = self.read_rows()["T-239"]
        r = self.requeue()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.read_rows()["T-239"], before)

    def test_handed_over_row_inside_its_lease_is_requeued_but_a_building_one_is_not(self):
        # T-402, 2026-12-31: build-task keeps its claim after hand-over, so a red PR sat 6 h behind the lease (T-243, PR 319)
        self.put_csv([row("T-239", status="In review", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", PR="#7", Updated=ago(1), **{"Next step": "handed to pr-watch #7"})])
        r = self.requeue()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.read_rows()["T-239"]
        self.assertEqual((got["Status"], got["Holder"], got["Updated"], got["Branch"]), ("Building", "", "", "feat/t239-x"))
        for status, nxt in (("In review", "waits for the Opus review"), ("Building", "handed to pr-watch #7"), ("Building", "writing tests")):
            with self.subTest(status=status, nxt=nxt):
                self.put_csv([row("T-239", status=status, Holder="vps:r1:a1b2c3", Branch="feat/t239-x", Updated=ago(1), **{"Next step": nxt})])
                before = self.read_rows()["T-239"]
                self.assertEqual(self.requeue().returncode, 2)
                self.assertEqual(self.read_rows()["T-239"], before)

    def test_04_done_cancelled_parked_blocked_are_refused(self):
        for st in ("Done", "Cancelled", "Parked", "Blocked"):
            with self.subTest(st):
                self.put_csv([row("T-239", status=st, Branch="feat/t239-x")])
                before = self.read_rows()["T-239"]
                r = self.requeue()
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.read_rows()["T-239"], before)

    def test_05_note_is_required_and_task_must_exist(self):
        self.put_csv([row("T-239", status="Building", Branch="feat/t239-x")])
        self.assertEqual(self.run_tracker("requeue", "T-239", "--project", "proj-a").returncode, 2)
        self.assertEqual(self.requeue("T-999").returncode, 2)

    def test_a_note_stamps_a_queued_card_and_leaves_a_lease_alone(self):
        # 2026-12-22: build-dispatch waits for a stamp newer than the hand-back; a note left none, so corrected cards never rebuilt
        note = ("note", "T-239", "trim the tests", "--project", "proj-a")
        self.put_csv([row("T-239", status="Not started")])
        self.assertEqual(self.run_tracker(*note).returncode, 0)
        self.assertTrue(self.read_rows()["T-239"]["Updated"])
        old = ago(1)
        self.put_csv([row("T-239", status="Building", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", Updated=old)])
        self.assertEqual(self.run_tracker(*note).returncode, 0)
        self.assertEqual(self.read_rows()["T-239"]["Updated"], old, "a held row's Updated is its lease")

    def test_a_correction_on_a_released_row_ends_the_planner_wait(self):
        # 2026-12-28: oplify-api T-491 and founderos-jobs T-101 were corrected after the hand-back and still "waits for its planner"
        loader = importlib.machinery.SourceFileLoader("build_dispatch_mod", BUILD_DISPATCH)
        bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(bd)
        state = os.path.join(self.d, "bt-state")
        marker = os.path.join(state, "planner", "proj-a.T-239")
        writef(marker, "handed back\n")
        os.utime(marker, (time.time() - 3600,) * 2)
        note = ("note", "T-239", "Objective: x", "--label", "Objective", "--project", "proj-a")
        field = ("set", "T-239", "--field", "Next step", "--value", "build it", "--project", "proj-a")
        held = {"Holder": "vps:r1:a1b2c3", "Updated": ago(1)}
        with mock.patch.dict(os.environ, {"BUILD_TASK_STATE_DIR": state}):
            for cmd, status, extra, wakes in (
                (note, "Claimed", {}, True), (field, "Building", {}, True), (note, "Building", {"Depends_on": "T-1"}, True),
                (note, "In review", {}, True), (field, "In review", {}, True), (note, "In review", held, False),
                (note + ("--quiet",), "Claimed", {}, False), (note, "Building", held, False), (note, "Waiting", {}, False),
            ):
                with self.subTest(cmd=cmd[0], status=status, extra=extra):
                    self.put_csv([row("T-239", status=status, Branch="feat/t239-x", **{k.replace("_", " "): v for k, v in extra.items()}),
                                  row("T-1", status="Not started")])
                    self.assertEqual(self.run_tracker(*cmd).returncode, 0)
                    got = self.read_rows()["T-239"]
                    self.assertEqual(got["Updated"], extra.get("Updated", ""), "a stamped Updated reads as a live claim")
                    self.assertEqual(bool(got.get("Answered")), wakes)
                    self.assertEqual(bd.waits_for_planner("proj-a", {"task": "T-239", "updated": "", "answered": got.get("Answered", "")}), not wakes)

    def test_rewriting_the_card_with_set_stamps_a_queued_row(self):
        # T-320/T-322: project-plan corrects a card with `tracker set`, which must wake any Not started row and leave held leases alone
        old = ago(1)
        for field, held, woken in (("Notes", False, True), ("Next step", False, True), ("Notes", True, False), ("Next step", True, False)):
            with self.subTest(field=field, held=held):
                extra = {"Status": "Building", "Holder": "vps:r1:a1b2c3", "Branch": "feat/t239-x"} if held else {"Status": "Not started"}
                status = extra.pop("Status")
                self.put_csv([row("T-239", status=status, Updated=old, **extra)])
                r = self.run_tracker("set", "T-239", "--field", field, "--value", "Done when: (1) x", "--project", "proj-a")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.read_rows()["T-239"]["Updated"] != old, woken)

    def test_set_acceptance_criteria_releases_waits_for_planner(self):
        # T-320: a tracker with both Notes and Acceptance criteria did not stamp Updated on `set --field "Acceptance criteria"`
        loader = importlib.machinery.SourceFileLoader("build_dispatch_mod", BUILD_DISPATCH)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        bd = importlib.util.module_from_spec(spec)
        loader.exec_module(bd)

        state = os.path.join(self.d, "bt-state")
        marker = os.path.join(state, "planner", "proj-a.T-239")
        writef(marker, "2026-12-25T00:00Z\n")
        marker_ts = time.time() - 3600
        os.utime(marker, (marker_ts, marker_ts))

        hdr = HEADER + ["Acceptance criteria"]
        self.put_csv([row("T-239", status="Not started", Updated="", **{"Acceptance criteria": "old"})], header=hdr)
        with mock.patch.dict(os.environ, {"BUILD_TASK_STATE_DIR": state}):
            before_next = json.loads(self.run_tracker("next", "--project", "proj-a", "--json").stdout)
            before_row = next(x for x in before_next["new"] if x["task"] == "T-239")
            self.assertTrue(bd.waits_for_planner("proj-a", before_row))

            r = self.run_tracker("set", "T-239", "--field", "Acceptance criteria", "--value", "Done when: (1) repaired", "--project", "proj-a")
            self.assertEqual(r.returncode, 0, r.stderr)
            after_next = json.loads(self.run_tracker("next", "--project", "proj-a", "--json").stdout)
            after_row = next(x for x in after_next["new"] if x["task"] == "T-239")
            self.assertTrue(after_row["updated"], "tracker set on Acceptance criteria must stamp Updated")
            self.assertFalse(bd.waits_for_planner("proj-a", after_row))

            # Any other editable column (Milestone, Next step) and `tracker doc` also release waits_for_planner,
            # matching project-plan step 5 ("Any change after the note puts the row back in the queue").
            for cmd in (
                ("set", "T-239", "--field", "Milestone", "--value", "M2", "--project", "proj-a"),
                ("set", "T-239", "--field", "Next step", "--value", "re-run gate", "--project", "proj-a"),
                ("doc", "T-239", "--path", "docs/t239.md", "--by", "claude/opus@vps", "--project", "proj-a"),
            ):
                with self.subTest(cmd=cmd[:4]):
                    self.put_csv([row("T-239", status="Not started", Updated="", **{"Acceptance criteria": "Done when: (1) repaired"})], header=hdr)
                    b_next = json.loads(self.run_tracker("next", "--project", "proj-a", "--json").stdout)
                    b_row = next(x for x in b_next["new"] if x["task"] == "T-239")
                    self.assertTrue(bd.waits_for_planner("proj-a", b_row))
                    r = self.run_tracker(*cmd)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    a_next = json.loads(self.run_tracker("next", "--project", "proj-a", "--json").stdout)
                    a_row = next(x for x in a_next["new"] if x["task"] == "T-239")
                    self.assertTrue(a_row["updated"])
                    self.assertFalse(bd.waits_for_planner("proj-a", a_row))

    def test_set_card_content_columns_stamp_queued_row_and_keep_lease(self):
        # T-320: editable columns stamp Updated on Not started, never touch Claimed/Building leases, and lease columns stay refused
        hdr = HEADER + ["Acceptance criteria"]
        old = ago(1)
        fields = (
            ("Acceptance criteria", "Done when: (1) repaired"),
            ("Title", "Updated title"),
            ("Priority", "P1"),
            ("Type", "bug"),
            ("Depends on", "T-100"),
            ("Milestone", "M2"),
            ("Next step", "re-run gate"),
        )
        for field, value in fields:
            for status, extra, woken in (
                ("Not started", {}, True),
                ("Claimed", {"Holder": "vps:r1:a1b2c3"}, False),
                ("Building", {"Holder": "vps:r1:a1b2c3", "Branch": "feat/t239-x"}, False),
            ):
                with self.subTest(field=field, status=status):
                    self.put_csv([row("T-239", status=status, Updated=old, **extra)], header=hdr)
                    r = self.run_tracker("set", "T-239", "--field", field, "--value", value, "--project", "proj-a")
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(self.read_rows()["T-239"]["Updated"] != old, woken)
        self.put_csv([row("T-239", status="Not started", Updated=old)], header=hdr)
        for lease_col in ("Holder", "Environment", "Run", "Updated"):
            with self.subTest(lease_col=lease_col):
                r = self.run_tracker("set", "T-239", "--field", lease_col, "--value", "x", "--project", "proj-a")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("claim and release", r.stderr)
                self.assertEqual(self.read_rows()["T-239"]["Updated"], old)

    def test_a_quiet_note_leaves_a_handed_back_card_waiting(self):
        # T-304: failure-classes' repeat note re-queued T-293 after each hand-back, 4 builds on the same finding
        old = ago(1)
        self.put_csv([row("T-239", status="Not started", Updated=old)])
        self.assertEqual(self.run_tracker("note", "T-239", "repeat 2026-12-23: 6 in 7 d", "--quiet", "--project", "proj-a").returncode, 0)
        r = self.read_rows()["T-239"]
        self.assertEqual(r["Updated"], old)
        self.assertIn("6 in 7 d", " ".join(v or "" for v in r.values()))

    def test_an_evidence_note_leaves_a_handed_back_card_waiting(self):
        # T-304 verify 2026-12-24: telegram-triage's Evidence line re-queued T-292, which build-dispatch then rebuilt twice
        old = ago(1)
        self.put_csv([row("T-239", status="Not started", Updated=old)])
        self.assertEqual(self.run_tracker("note", "T-239", "seen again in Telegram, run 1ed9c02c", "--label", "Evidence", "--project", "proj-a").returncode, 0)
        self.assertEqual(self.read_rows()["T-239"]["Updated"], old)

    def test_06_usage_lists_requeue(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "bin", "tracker")) as f:
            self.assertIn("tracker requeue T-NNN", f.read())


class TestOutageOnTheRealTracker(AuditSandbox):
    """pr-watch sees a billing red after its rerun; the row is written by the real tracker, which accepts a block on any unheld row."""

    def tick(self, rows):
        self.put_csv(rows)
        state = os.path.join(self.d, "pw")
        os.makedirs(state, exist_ok=True)
        writef(os.path.join(state, "acme_app-7.json"), json.dumps(
            {"repo": "acme/app", "n": 7, "then": "merge", "sha": SHA, "added_at": 1800000000, "reruns": 1, "rerun_at": 0, "ns_period": "",
             "state": "pending", "task": "T-239", "project": "proj-a"}))
        pr = json.dumps({"state": "OPEN", "headRefOid": SHA, "statusCheckRollup": RED})
        real_gh = os.path.join(self.bin, "gh-api")
        if not os.path.exists(real_gh):
            os.rename(os.path.join(self.bin, "gh"), real_gh)
        for name, body in (
            ("gh", f'case "$1 $2" in "pr view") echo {shlex.quote(pr)};; "run view") [[ "$*" == *--log-failed* ]] || echo {shlex.quote(OUTAGE)};; '
                   f'*) exec {shlex.quote(real_gh)} "$@";; esac'),
            ("tracker", f'exec {shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(TRACKER))} "$@"'),
            ("claude-notify", "exit 0"),
        ):
            writef(os.path.join(self.bin, name), f"#!/bin/bash\n{body}\n")
            os.chmod(os.path.join(self.bin, name), 0o755)
        env = {**self.env, "PR_WATCH_DIR": state, "PR_WATCH_RERUN_GRACE": "0", "PR_WATCH_NOW": "1800000600", "PR_WATCH_CONF_DIR": self.conf_dir}
        r = subprocess.run(["bash", PR_WATCH, "tick"], cwd=self.cwd, env=env, capture_output=True, text=True)
        return self.read_rows()["T-239"], r.stdout + r.stderr

    def test_07_an_active_row_past_its_lease_is_blocked_on_the_cause(self):
        got, out = self.tick([row("T-239", status="In review", Holder="vps:r1:a1b2c3", Branch="feat/t239-x", PR="#7", Updated=ago(10))])
        self.assertEqual((got["Status"], got.get("Cause")), ("Blocked", "app-ci-billing"), out)

    def test_08_closed_parked_and_blocked_rows_only_get_the_note(self):
        for st, kw in (("Done", {}), ("Cancelled", {}), ("Parked", {}), ("Blocked", {"Blocker": "needs founder: which colour?"})):
            with self.subTest(st):
                got, out = self.tick([row("T-239", status=st, Branch="feat/t239-x", PR="#7", **kw)])
                self.assertEqual((got["Status"], got["Blocker"]), (st, kw.get("Blocker", "")), out)
                self.assertIn("red after one rerun", got["Notes"], out)


if __name__ == "__main__":
    unittest.main()
