#!/usr/bin/env python3
"""T-240: the routine-sweep lane watchdog against the real `tracker` (its duplicate check refuses a look-alike title with exit 5).
No network, stdlib only. Usage: python3 routines/tests/test_lane_watchdog.py
"""
import json
import os
import shlex
import subprocess
import sys
import unittest

from test_tracker_audit import TRACKER, AuditSandbox, ago, row, writef

SWEEP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "routine-sweep")
STUBS = {
    "tracker": f'exec {shlex.quote(sys.executable)} {shlex.quote(os.path.abspath(TRACKER))} "$@"',
    # the lane is not held off, except agent-setup's own
    "routine-switch": '[ "$2" = agent-setup ] && { echo "paused by x"; exit 0; }; exit 1',
    "claude-notify": "exit 0", "claude-routine": "exit 0", "runs": "exit 0", "failure-classes": "cat >/dev/null", "journalctl": "exit 0",
}


class LaneWatchdog(AuditSandbox):
    def setUp(self):
        super().setUp()
        self.write_conf("agent-setup")
        self.write_conf("proj-a", tracker_repo="acme/lane-a")
        self.write_conf("proj-b", tracker_repo="acme/lane-b")
        for name, body in STUBS.items():
            writef(os.path.join(self.bin, name), f"#!/bin/bash\n{body}\n")
            os.chmod(os.path.join(self.bin, name), 0o755)
        for lane in ("lane-a", "lane-b"):
            self.put_csv([row("T-5", title="Build the export button", Notes="Done when: the button exports a file.")], tracker_repo=f"acme/{lane}")
        self.state = os.path.join(self.d, "sweep")
        writef(self.runs_file, "".join(json.dumps({"run": n, "routine": n, "project": n, "start": ago(5), "end": ago(5),
                                                   "result": "failed:stalled", "why": "no progress"}) + "\n" for n in ("proj-a", "proj-b")))

    def sweep(self):
        env = {**self.env, "SWEEP_NO_SUDO": "1", "SWEEP_CONF_DIR": self.conf_dir, "SWEEP_STATE_DIR": self.state, "SWEEP_HOME": self.d,
               "SWEEP_PROFILE_ENV": "/dev/null", "SWEEP_GUARD_DIR": "/nonexistent"}
        r = subprocess.run(["bash", SWEEP], cwd=self.cwd, env=env, capture_output=True, text=True)
        return r.stdout + r.stderr

    def next_day(self):
        for f in os.listdir(self.state):
            if f.startswith("lane-stalled-"):
                os.remove(os.path.join(self.state, f))

    def cards(self, lane):
        return [r for r in self.read_rows().values() if r["Title"] == f"Lane {lane} finished nothing in 24 h"]

    def test_01_two_lanes_stalled_on_one_day_get_a_card_each(self):
        self.put_csv([])
        out = self.sweep()
        self.assertEqual((len(self.cards("proj-a")), len(self.cards("proj-b"))), (1, 1), out)

    def test_02_still_stalled_the_next_day_notes_the_open_card(self):
        self.put_csv([])
        self.sweep()
        self.next_day()
        out = self.sweep()
        self.assertNotIn("failed", "\n".join(x for x in out.splitlines() if "lane watchdog" in x))
        self.assertEqual(len(self.cards("proj-a")), 1, out)
        self.assertIn("lane proj-a finished nothing in 24 h (", self.cards("proj-a")[0]["Notes"])
        self.assertTrue([f for f in os.listdir(self.state) if f.startswith("lane-stalled-proj-a-")], out)

    def test_03_stalled_again_after_the_card_closed_files_a_new_one(self):
        self.put_csv([row("T-9", title="Lane proj-a finished nothing in 24 h", status="Done", Updated=ago(120)),
                      row("T-10", title="Lane proj-b finished nothing in 24 h", status="Done", Updated=ago(120))])
        out = self.sweep()
        got = self.cards("proj-a")
        self.assertEqual([r["Status"] for r in got], ["Done", "Not started"], out)
        self.assertIn("Not duplicate of T-9", got[1]["Notes"])


if __name__ == "__main__":
    unittest.main()
