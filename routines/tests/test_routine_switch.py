#!/usr/bin/env python3
"""routines/bin/routine-switch against fake confs, a fake tracker, systemctl and claude-notify, and a fake ledger. Also the
switch gate in claude-routine (exit_if_paused) and routine-sweep. No network. Usage: python3 routines/tests/test_routine_switch.py"""
import datetime
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
SWITCH = BIN / "routine-switch"


def iso(minutes_from_now):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes_from_now)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


CONFS = {
    "agent-setup": "REPO=claude-agent-setup\nCODE_REPO=o/claude-agent-setup\nTRACKER_REPO=o/t\nDISPATCH=1\nGATE='bash t.sh'\n",
    "founderos-jobs": "REPO=FounderOS\nCODE_REPO=o/FounderOS\nTRACKER_REPO=o/t\nDISPATCH=1\nGATE='pnpm test'\n",
    "oplify-api": "REPO=oplify-messaging-api\nCODE_REPO=x/oplify-messaging-api\nTRACKER_REPO=o/oplify-tracker\n",
    "oplify-app": "REPO=oplify-messaging-app\nCODE_REPO=x/oplify-messaging-app\nTRACKER_REPO=o/oplify-tracker\n",
    "supervisor": "REPO=claude-agent-setup\n",
    "pr-review": "REPO=claude-agent-setup\n",
    "old": "REPO=x\nPAUSED=1   # off in git\n",
}


class Switch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        (t / "conf").mkdir()
        for n, body in CONFS.items():
            (t / "conf" / f"{n}.conf").write_text(body)
        (t / "conf" / "routines.env").write_text("NOTIFY_TZ=UTC\n")
        (t / "tracker").write_text('#!/bin/bash\necho "$*" >>"$FAKE/tracker.log"\n'
                                   '[ "${@: -1}" = oplify-app ] && exit 1\n'
                                   'echo \'{"next":{"kind":"NEW"},"new":[{"task":"T-1"},{"task":"T-2"}],"leftover":[{"task":"T-3"}]}\'\n')
        (t / "systemctl").write_text('#!/bin/bash\ncase "$2" in claude-routine@oplify-api.timer) '
                                     'printf "ActiveState=active\\nNextElapseUSecRealtime=Thu 2026-12-17 09:30:00 UTC\\n";; '
                                     '*) printf "ActiveState=inactive\\nNextElapseUSecRealtime=\\n";; esac\n')
        (t / "notify").write_text('#!/bin/bash\nk=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }\necho "$k" >>"$FAKE/sent.kinds"\necho "$1" >>"$FAKE/sent"\n')
        for f in ("tracker", "systemctl", "notify"):
            (t / f).chmod(0o755)
        self.env = dict(os.environ, SWITCH_FILE=str(t / "state" / "switch.json"), SWITCH_CONF_DIR=str(t / "conf"),
                        RUNS_FILE=str(t / "runs.jsonl"), SWITCH_TRACKER=str(t / "tracker"),
                        SWITCH_SYSTEMCTL=str(t / "systemctl"), SWITCH_NOTIFY=str(t / "notify"), FAKE=str(t))

    def sw(self, *a, rc=0, stdin=None):
        p = subprocess.run([str(SWITCH), *a], env=self.env, capture_output=True, text=True, input=stdin)
        self.assertEqual(p.returncode, rc, p.stderr + p.stdout)
        return p.stdout

    def states(self):
        return {r["name"]: r["state"] for r in json.loads(self.sw("list", "--json"))["routines"]}

    def audit(self):
        return [json.loads(x) for x in (self.t / "state" / "switch-audit.jsonl").read_text().splitlines()]

    def test_nothing_switched_all_on_but_conf_paused(self):
        s = self.states()
        self.assertEqual(s["old"], "conf")
        self.assertEqual({v for k, v in s.items() if k != "old"}, {"on"})
        self.assertEqual(self.sw("paused"), "")
        self.sw("is-off", "agent-setup", rc=1)

    def test_off_then_on(self):
        out = self.sw("off", "--by", "telegram:1")
        self.assertIn("agent-setup: on -> off", out)
        self.assertNotIn("old:", out)   # PAUSED=1 in the conf stays "conf"
        self.assertEqual(set(self.sw("paused").split()), set(CONFS))
        self.assertIn("switched off by telegram:1", self.sw("is-off", "supervisor"))
        self.sw("resume", "supervisor", rc=3)   # one resume while everything is off is refused, not half-applied
        self.sw("on")
        self.assertEqual(self.sw("paused"), "")
        a = self.audit()
        self.assertEqual([x["op"] for x in a], ["off", "on"])
        self.assertEqual(a[0]["by"], "telegram:1")
        self.assertEqual(len(a[0]["changed"]), len(CONFS) - 1)

    def test_on_keep_paused_keeps_paused_lanes_off(self):
        # T-229: pause every other lane by name before ending the global off state so client lanes never come on
        self.sw("focus", "agent-setup", "--for", "2h")
        self.sw("pause", "oplify-app", "--for", "focus")
        self.sw("off", "--by", "operator")
        self.sw("pause", "oplify-api", "--by", "operator")
        self.sw("pause", "founderos-jobs", "--by", "operator")
        self.sw("runner", "agent-setup", "build-task")
        self.sw("on", "--keep-paused", "--by", "operator")
        s = self.states()
        self.assertEqual(s["agent-setup"], "on")
        self.assertEqual(s["supervisor"], "on")
        self.assertEqual(s["pr-review"], "on")
        self.assertEqual(s["oplify-api"], "paused")
        self.assertEqual(s["founderos-jobs"], "paused")
        self.assertEqual(s["oplify-app"], "on")   # focus ended, so its focus-tied pause dropped
        self.assertEqual(s["old"], "conf")
        self.assertEqual(set(self.sw("paused").split()), {"oplify-api", "founderos-jobs"})
        self.assertIn("paused by operator", self.sw("is-off", "oplify-api"))
        self.sw("is-off", "agent-setup", rc=1)
        self.assertEqual(self.sw("runner", "agent-setup").strip(), "build-task")
        last_audit = self.audit()[-1]
        self.assertEqual(last_audit["op"], "on")
        self.assertTrue(last_audit.get("keep_paused"))
        self.assertIn(["oplify-api", "off", "paused"], last_audit["changed"])
        self.assertIn(["agent-setup", "off", "on"], last_audit["changed"])
        # Lanes can now be brought on one at a time while client lanes remain paused
        self.sw("resume", "founderos-jobs")
        s = self.states()
        self.assertEqual(s["founderos-jobs"], "on")
        self.assertEqual(s["oplify-api"], "paused")
        # Plain `on` still clears pauses as before
        self.sw("on")
        self.assertEqual(self.sw("paused"), "")
        # --keep-paused is only valid with `on`
        self.sw("off", "--keep-paused", rc=64)
        self.sw("pause", "oplify-api", "--keep-paused", rc=64)

    def test_pause_resume_one(self):
        self.sw("pause", "oplify-api")
        self.assertEqual(self.sw("paused").split(), ["oplify-api"])
        self.sw("pause", "nope", rc=3)
        self.sw("resume", "oplify-api")
        self.assertEqual(self.sw("paused"), "")

    def test_focus_by_repo_keeps_health_and_restores_exact_state(self):
        self.sw("pause", "oplify-app")
        out = json.loads(self.sw("focus", "FounderOS", "--for", "2h", "--json"))
        self.assertEqual(out["routines"], ["founderos-jobs"])
        s = self.states()
        self.assertEqual(s["founderos-jobs"], "focused")
        self.assertEqual(s["supervisor"], "kept")
        self.assertEqual(s["pr-review"], "focus-paused")
        self.assertEqual(s["agent-setup"], "focus-paused")
        self.assertEqual(s["oplify-app"], "paused")   # paused before the focus: still paused, by hand
        self.sw("unfocus")
        s = self.states()
        self.assertEqual(s["oplify-app"], "paused")
        self.assertEqual({k for k, v in s.items() if v == "on"}, set(CONFS) - {"old", "oplify-app"})

    def test_timed_pause_expires_by_itself(self):
        self.sw("pause", "oplify-api", "--for", "2h")
        self.assertEqual(self.sw("paused").split(), ["oplify-api"])
        sw = self.t / "state" / "switch.json"
        st = json.loads(sw.read_text())
        st["paused"]["oplify-api"]["until"] = iso(-1)
        sw.write_text(json.dumps(st))
        self.assertEqual(self.sw("paused"), "")
        self.assertEqual(self.states()["oplify-api"], "on")
        self.sw("pause", "oplify-app")   # no --for: a hand pause that never expires
        st = json.loads(sw.read_text())
        self.assertNotIn("until", st["paused"]["oplify-app"])
        self.assertEqual(self.sw("paused").split(), ["oplify-app"])

    def test_pause_for_focus_is_released_by_unfocus_and_by_expiry(self):
        self.sw("pause", "oplify-app")   # by hand, during the focus
        self.sw("focus", "FounderOS", "--for", "2h")
        self.sw("pause", "oplify-api", "--for", "focus")
        s = self.states()
        self.assertEqual((s["oplify-api"], s["oplify-app"]), ("paused", "paused"))
        self.sw("unfocus")
        s = self.states()
        self.assertEqual((s["oplify-api"], s["oplify-app"]), ("on", "paused"))   # hand pause stays
        self.sw("pause", "oplify-api", "--for", "focus", rc=3)                  # no focus live: refused
        self.sw("focus", "FounderOS", "--for", "2h")
        self.sw("pause", "oplify-api", "--for", "focus")
        sw = self.t / "state" / "switch.json"
        st = json.loads(sw.read_text())
        st["focus"]["until"] = iso(-1)
        sw.write_text(json.dumps(st))
        s = self.states()
        self.assertEqual((s["oplify-api"], s["oplify-app"]), ("on", "paused"))   # focus time ran out: released too

    def test_focus_targets(self):
        r = lambda t: json.loads(self.sw("focus", t, "--json"))["routines"]
        self.assertEqual(r("agent-setup"), ["agent-setup"])
        self.assertEqual(r("claude-agent-setup"), ["agent-setup"])   # CODE_REPO wins over REPO (supervisor has REPO only)
        self.assertEqual(r("o/FounderOS"), ["founderos-jobs"])
        self.assertEqual(r("oplify"), ["oplify-api", "oplify-app"])
        self.assertEqual(r("oplify-tracker"), ["oplify-api", "oplify-app"])
        p = subprocess.run([str(SWITCH), "focus", "nothing-here"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 3)
        self.assertIn("unknown_target", p.stderr)
        self.sw("focus", "x", "--for", "9d", rc=64)

    def test_focus_keep_from_routines_env(self):
        (self.t / "conf" / "routines.env").write_text('FOCUS_KEEP="pr-review"\n')
        self.sw("focus", "agent-setup")
        s = self.states()
        self.assertEqual(s["pr-review"], "kept")
        self.assertEqual(s["supervisor"], "focus-paused")

    def test_expired_focus_counts_as_gone_and_expire_records_it(self):
        st = self.t / "state"
        st.mkdir()
        (st / "switch.json").write_text(json.dumps({"focus": {"target": "agent-setup", "routines": ["agent-setup"], "until": iso(-1)}}))
        self.assertEqual(self.sw("paused"), "")
        self.assertIn("focus on agent-setup ended", self.sw("expire"))
        self.assertIn("Focus on agent-setup ended", (self.t / "sent").read_text())
        self.assertEqual(self.audit()[-1]["op"], "expire")
        self.assertEqual(self.sw("expire"), "")   # once
        self.assertEqual(len((self.t / "sent").read_text().splitlines()), 2)   # one message (two lines)
        self.assertEqual((self.t / "sent.kinds").read_text().strip(), "log")

    def test_broken_switch_file_fails_open_for_is_off(self):
        st = self.t / "state"
        st.mkdir()
        (st / "switch.json").write_text("{nope")
        self.sw("is-off", "agent-setup", rc=2)

    def test_list_fields(self):
        (self.t / "runs.jsonl").write_text(
            json.dumps({"routine": "oplify-api", "start": iso(-90), "end": iso(-80), "result": "merged", "why": "PR #2 merged"}) + "\n"
            + json.dumps({"routine": "founderos-jobs", "start": iso(-5), "end": None, "result": None}) + "\nnot json\n")
        rows = {r["name"]: r for r in json.loads(self.sw("list", "--json"))["routines"]}
        api = rows["oplify-api"]
        self.assertEqual(api["next"], "2026-12-17T09:30:00Z")
        self.assertEqual(api["last"]["result"], "merged")
        self.assertEqual(api["ready"], 3)
        self.assertFalse(api["running"])
        self.assertTrue(rows["founderos-jobs"]["running"])
        self.assertTrue(rows["founderos-jobs"]["dispatch"])
        self.assertIsNone(rows["founderos-jobs"]["next"])
        self.assertIsNone(rows["oplify-app"]["ready"])   # tracker failed: unknown, not 0
        self.assertIsNone(rows["supervisor"]["ready"])   # no tracker
        self.assertIsNone(rows["supervisor"]["next"])    # timer not active

    def test_serve_protocol(self):
        ans = json.loads(self.sw("serve", stdin=json.dumps({"op": "focus", "target": "oplify", "for": "1m", "by": "telegram:42"}) + "\n"))
        self.assertTrue(ans["ok"])
        self.assertEqual(ans["routines"], ["oplify-api", "oplify-app"])
        self.assertEqual(ans["switch"]["focus"]["by"], "telegram:42")
        self.assertEqual(self.audit()[-1]["by"], "telegram:42")
        ans = json.loads(self.sw("serve", stdin=json.dumps({"op": "list"}) + "\n"))
        self.assertEqual(ans["event"], "list")
        self.assertEqual(len(ans["routines"]), len(CONFS))
        for bad in ("nope\n", json.dumps({"op": "rm -rf"}) + "\n", json.dumps({"op": "pause", "name": "../x"}) + "\n",
                    json.dumps({"op": "off", "by": "a\nb"}) + "\n", ""):
            ans = json.loads(self.sw("serve", stdin=bad))
            self.assertEqual((ans["ok"], ans["reason"]), (False, "bad_request"), bad)
        ans = json.loads(self.sw("serve", stdin=json.dumps({"op": "focus", "target": "zzz"}) + "\n"))
        self.assertEqual(ans["reason"], "unknown_target")
        ans = json.loads(self.sw("serve", stdin=json.dumps({"op": "focus", "target": "oplify", "for": "1y"}) + "\n"))
        self.assertEqual(ans["reason"], "bad_duration")

    def test_claude_routine_gate(self):
        """exit_if_paused in claude-routine: switched off = exit 0 before anything starts; exit 1 or broken = runs."""
        src = (BIN / "claude-routine").read_text()
        fn = src[src.index("exit_if_paused() {"):]
        fn = fn[:fn.index("\n}\n") + 3]
        env = dict(self.env, ROUTINE_SWITCH=str(SWITCH))
        run = lambda: subprocess.run(["bash", "-c", fn + 'PAUSED=0; exit_if_paused oplify-api; echo RAN'], env=env, capture_output=True, text=True)
        self.assertIn("RAN", run().stdout)
        self.sw("pause", "oplify-api")
        r = run()
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIn("switched off", r.stderr)
        (self.t / "state" / "switch.json").write_text("{broken")
        r = run()
        self.assertIn("RAN", r.stdout)
        self.assertIn("switch not readable", r.stderr)
        env["ROUTINE_SWITCH"] = "/nonexistent/routine-switch"
        self.assertIn("RAN", run().stdout)

    def test_runner_build_task_refused_without_gate(self):
        # oplify-api has no GATE= in its conf: the switch is refused with task-doc's reason and nothing is stored
        p = subprocess.run([str(SWITCH), "runner", "oplify-api", "build-task"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("lane oplify-api has no usable GATE= in its conf", p.stderr)
        self.assertEqual(self.sw("runner", "oplify-api").strip(), "claude")
        self.assertFalse((self.t / "state" / "switch.json").exists() and "oplify-api" in (self.t / "state" / "switch.json").read_text())
        # claude is always allowed, and a lane with a GATE= may switch
        self.sw("runner", "oplify-api", "claude")
        self.sw("runner", "agent-setup", "build-task")

    def test_runner_get_set_default_rollback_list_and_unreadable(self):
        # No entry and no RUNNER= in conf -> claude
        self.assertEqual(self.sw("runner", "agent-setup").strip(), "claude")
        # RUNNER=build-task in conf is default under stored value
        (self.t / "conf" / "agent-setup.conf").write_text(CONFS["agent-setup"] + "RUNNER=build-task\n")
        self.assertEqual(self.sw("runner", "agent-setup").strip(), "build-task")
        # list shows runner when it is build-task, omits for claude
        txt = self.sw("list")
        line_as = next(l for l in txt.splitlines() if l.startswith("agent-setup "))
        line_fj = next(l for l in txt.splitlines() if l.startswith("founderos-jobs "))
        self.assertIn("build-task", line_as)
        self.assertNotIn("build-task", line_fj)
        # Stored value overrides RUNNER= in conf (rollback to claude)
        self.sw("runner", "agent-setup", "claude")
        self.assertEqual(self.sw("runner", "agent-setup").strip(), "claude")
        # Store build-task on a conf without RUNNER=
        self.sw("runner", "founderos-jobs", "build-task")
        self.assertEqual(self.sw("runner", "founderos-jobs").strip(), "build-task")
        # routine-switch off then on preserves stored runners
        self.sw("off")
        self.sw("on")
        self.assertEqual(self.sw("runner", "founderos-jobs").strip(), "build-task")
        # Bad runner value or unknown routine is refused
        self.sw("runner", "founderos-jobs", "bogus", rc=64)
        self.sw("runner", "nope", "build-task", rc=3)
        # Unreadable state file means claude
        (self.t / "state" / "switch.json").write_text("{broken")
        self.assertEqual(self.sw("runner", "agent-setup").strip(), "claude")
        self.assertEqual(self.sw("runner", "founderos-jobs").strip(), "claude")


if __name__ == "__main__":
    unittest.main()
