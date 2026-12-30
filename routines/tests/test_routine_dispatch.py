#!/usr/bin/env python3
"""routines/bin/routine-dispatch against fake confs, a fake tracker, a fake ledger and a fake claude-routine. No network.
Usage: python3 routines/tests/test_routine_dispatch.py"""
import datetime
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

DISPATCH = Path(__file__).resolve().parent.parent / "bin" / "routine-dispatch"


def iso(minutes_ago):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = self.t = Path(self.tmp.name)
        for d in ("conf", "next", "home"):
            (t / d).mkdir()
        (t / "tracker").write_text('#!/bin/bash\n'
            '[ "$1" = free-run ] && { echo "$*" >>"$FAKE_NEXT/freed.log"; cp "$FAKE_NEXT/${@: -1}.after" "$FAKE_NEXT/${@: -1}.json"; '
            'echo "freed T-1 (run $2)"; exit 0; }\ncat "$FAKE_NEXT/${@: -1}.json" 2>/dev/null || echo \'{"next":{"kind":"NONE"}}\'\n')
        (t / "start").write_text('#!/bin/bash\necho "$1 $DISPATCH_PROFILE${DISPATCH_ARG:+ $DISPATCH_ARG}" >>"$FAKE_STARTS"\n')
        (t / "notify").write_text('#!/bin/bash\nk=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }\necho "$k" >>"$FAKE_SENT.kinds"\necho "$1" >>"$FAKE_SENT"\n')
        # gh-push-canary: the word in $FAKE_NEXT/canary (default ok); exit 2 unless ok. gh: `pr view` answers $FAKE_NEXT/pr.json
        (t / "canary").write_text('#!/bin/bash\necho "$*" >>"$FAKE_NEXT/canary.log"; w=$(cat "$FAKE_NEXT/canary" 2>/dev/null || echo ok)\n'
                                  'echo "$w"; [ "$w" = ok ]  || exit 2\n')
        (t / "gh").write_text('#!/bin/bash\necho "$*" >>"$FAKE_NEXT/gh.log"; cat "$FAKE_NEXT/pr.json" 2>/dev/null || exit 1\n')
        # lane-gate: logs its arguments, exits with the number in $FAKE_NEXT/gate (default 0 = run, 10 = skip)
        (t / "gate").write_text('#!/bin/bash\necho "$*" >>"$FAKE_NEXT/gate.log"; echo "gate says skip"; exit "$(cat "$FAKE_NEXT/gate" 2>/dev/null || echo 0)"\n')
        for f in ("tracker", "start", "notify", "canary", "gh", "gate"):
            (t / f).chmod(0o755)
        self.env = dict(os.environ, DISPATCH_CONF_DIR=str(t / "conf"), RUNS_FILE=str(t / "runs.jsonl"),
                        DISPATCH_HOME=str(t / "home"), DISPATCH_TRACKER=str(t / "tracker"),
                        DISPATCH_START=str(t / "start"), DISPATCH_SLOTS="2", DISPATCH_RUNS="true", DISPATCH_STATE=str(t / "state"), BUILD_TASK_STATE_DIR=str(t / "build"), DISPATCH_NOTIFY=str(t / "notify"), FAKE_NEXT=str(t / "next"),
                        FAKE_STARTS=str(t / "starts"), FAKE_SENT=str(t / "sent"), DISPATCH_PROC=str(t / "proc"),
                        DISPATCH_CANARY=str(t / "canary"), DISPATCH_GH=str(t / "gh"), DISPATCH_LANE_GATE=str(t / "gate"),
                        DISPATCH_SWITCH=str(DISPATCH.parent / "routine-switch"), SWITCH_FILE=str(t / "switch.json"),
                        SWITCH_CONF_DIR=str(t / "conf"), SWITCH_NOTIFY=str(t / "notify"))

    def routine(self, name, prio=None, updated="2026-12-01T00:00Z", dispatch=1, profile="main,alt,alt2"):
        (self.t / "conf" / f"{name}.conf").write_text(
            f'PROFILE={profile}\nREPO={name}\nTRACKER_REPO=o/t\nDISPATCH={dispatch}\n')
        if prio:
            (self.t / "next" / f"{name}.json").write_text(json.dumps(
                {"next": {"kind": "NEW", "task": f"T-{name}"},
                 "new": [{"task": f"T-{name}", "priority": prio, "updated": updated}], "leftover": []}))

    def ledger(self, *rows):
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def run_dispatch(self, *a):
        p = subprocess.run([str(DISPATCH), *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        try:
            starts = (self.t / "starts").read_text().splitlines()
        except FileNotFoundError:
            starts = []
        return starts, p.stdout

    def test_two_highest_start_on_two_free_accounts(self):
        self.routine("low", "P2")
        self.routine("top", "P0")
        self.routine("mid", "P1")
        self.ledger({"run": "x", "start": iso(60), "end": iso(30), "account": "alt2", "result": "failed:limit"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["top main", "mid alt"], out)
        self.assertIn("low: T-low P2 waits, no free slot", out)

    def test_lane_gate_skip_starts_nothing_and_run_starts(self):
        self.routine("a", "P0")
        self.routine("b", "P1")
        (self.t / "next" / "gate").write_text("10")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("a: T-a P0 waits, lane-gate skips it (gate says skip)", out)
        (self.t / "next" / "gate").write_text("0")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "b alt"], out)
        self.assertEqual((self.t / "next" / "gate.log").read_text().split(), ["a", "b", "a", "b"])   # asked once per lane about to start, each tick

    def test_lane_gate_failing_or_missing_starts_the_lane(self):
        self.routine("a", "P0")
        (self.t / "next" / "gate").write_text("3")   # any exit but 10 = run
        self.assertEqual(self.run_dispatch()[0], ["a main"])
        (self.t / "starts").unlink()
        self.env["DISPATCH_LANE_GATE"] = str(self.t / "no-such-gate")
        self.assertEqual(self.run_dispatch()[0], ["a main"])

    def test_limit_skipped_until_reset(self):
        self.routine("a", "P1")
        self.ledger({"run": "x", "start": iso(400), "end": iso(360), "account": "main", "result": "failed:limit"},
                    {"run": "y", "start": iso(100), "end": iso(90), "account": "alt", "result": "blocked:limit"})
        starts, _ = self.run_dispatch()
        self.assertEqual(starts, ["a main"])   # main's limit is past the 5 h window, alt's is not

    def test_limit_row_uses_real_reset_at(self):
        self.routine("a", "P1", profile="main,alt")
        # 1. Early reset: hit 1 hour ago, reset_at 1 min ago -> picked again (not held for 5 h).
        self.ledger({"run": "e1", "start": iso(70), "end": iso(60), "account": "main",
                     "result": "failed:limit", "reset_at": iso(1)})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)

        # 2. Weekly limit: hit 6 hours ago, reset_at in 3 days -> still blocked (picks alt).
        (self.t / "starts").unlink()
        weekly = {"run": "w1", "start": iso(370), "end": iso(360), "account": "main",
                  "result": "failed:limit", "reset_at": iso(-3 * 24 * 60)}
        self.ledger(weekly)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a alt"], out)
        # Also matches bare result="limit" written by build-dispatch.
        (self.t / "starts").unlink()
        self.ledger({**weekly, "result": "limit"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a alt"], out)

        # 3. Inconclusive account-check does not clear weekly limit.
        (self.t / "starts").unlink()
        self.ledger(weekly, {"run": "u1", "start": iso(10), "end": iso(10), "account": "main",
                             "result": "failed:unknown", "routine": "account-check"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a alt"], out)

        # 4. Later passing account-check ends the weekly block early.
        (self.t / "starts").unlink()
        self.ledger(weekly, {"run": "ok1", "start": iso(5), "end": iso(5), "account": "main",
                             "result": "done", "routine": "account-check"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)

        # 5. Limit row without reset_at still blocks for 5 h (+4h59m blocked, +5h01m free).
        (self.t / "starts").unlink()
        self.ledger({"run": "n1", "start": iso(300), "end": iso(299), "account": "main", "result": "failed:limit"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a alt"], out)
        (self.t / "starts").unlink()
        self.ledger({"run": "n2", "start": iso(310), "end": iso(301), "account": "main", "result": "failed:limit"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)

    def test_dead_login_benches_the_account_a_question_does_not(self):
        # T-142: the dead login used to be recorded needs-you, so main got a new run every 40 min
        self.routine("a", "P1")
        self.ledger({"run": "x", "start": iso(30), "end": iso(20), "account": "main", "result": "blocked:login"})
        self.assertEqual(self.run_dispatch()[0], ["a alt"])
        (self.t / "starts").unlink()
        self.ledger({"run": "x", "start": iso(30), "end": iso(20), "account": "main", "result": "blocked:needs-you"})
        self.assertEqual(self.run_dispatch()[0], ["a main"])

    def test_account_out_reads_the_ledger_only(self):
        self.ledger({"run": "y", "start": iso(100), "end": iso(90), "account": "main", "result": "failed:limit"})
        out = subprocess.run([str(DISPATCH), "--account-out", "main"], env=self.env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIn("limit hit", out.stdout)
        # a recent interactive transcript does not make an account "out" for a handover
        d = self.t / "home" / ".claude-alt" / "projects" / "p"
        d.mkdir(parents=True)
        (d / "s.jsonl").write_text("{}")
        self.assertEqual(subprocess.run([str(DISPATCH), "--account-out", "alt"], env=self.env).returncode, 0)

    def test_handover_picks_first_account_not_out(self):
        """T-105: claude-handover main,alt with main at its limit starts on alt; all out names each reason."""
        self.ledger({"run": "y", "start": iso(100), "end": iso(90), "account": "main", "result": "failed:limit"})
        src = (DISPATCH.parent / "claude-handover").read_text()
        block = src.split("# >>> pick_profile\n")[1].split("# <<< pick_profile")[0]
        env = dict(self.env, HANDOVER_DISPATCH=str(DISPATCH))
        sh = lambda arg: subprocess.run(["bash", "-c", block + 'pick_profile "$1"', "x", arg], env=env, capture_output=True, text=True)
        self.assertEqual(sh("main,alt").stdout.strip(), "alt")
        self.assertEqual(sh("alt2").stdout.strip(), "alt2")
        self.ledger({"run": "y", "start": iso(100), "end": iso(90), "account": "main", "result": "failed:limit"},
                    {"run": "z", "start": iso(50), "end": iso(40), "account": "alt", "result": "failed:auth"})
        r = sh("main,alt")
        self.assertEqual(r.returncode, 1)
        self.assertIn("main: limit hit", r.stderr)
        self.assertIn("alt: failed:auth", r.stderr)

    def test_switched_off_routine_is_not_started(self):
        """T-190: a routine the runtime switch holds off (Pause, /routines off, /focus elsewhere) gets no run."""
        self.routine("a", "P0")
        self.routine("b", "P1")
        (self.t / "switch.json").write_text(json.dumps({"paused": {"a": {"by": "t", "at": iso(1)}}}))
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["b main"], out)
        self.assertIn("a: switched off (routine-switch)", out)
        (self.t / "switch.json").write_text(json.dumps({"focus": {"target": "a", "routines": ["a"], "until": None}}))
        (self.t / "starts").unlink()
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)

    def test_expired_focus_ends_with_one_telegram(self):
        self.routine("a", "P0")
        self.routine("b", "P1")
        (self.t / "switch.json").write_text(json.dumps({"focus": {"target": "a", "routines": ["a"], "until": iso(1)}}))
        starts, out = self.run_dispatch()
        self.assertEqual(sorted(starts), ["a main", "b alt"], out)
        self.assertIn("Focus on a ended", (self.t / "sent").read_text())
        self.assertIsNone(json.loads((self.t / "switch.json").read_text())["focus"])

    def test_no_ready_row_no_session(self):
        self.routine("a")
        self.routine("b")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [])
        self.assertIn("a: no ready row", out)

    def test_live_run_takes_slot_account_and_routine(self):
        self.routine("a", "P0")
        self.routine("b", "P1")
        self.ledger({"run": "x", "start": iso(20), "end": None, "result": None, "routine": "a", "account": "main"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["b alt"], out)   # 2 slots - 1 live; main busy; a already running

    def test_interactive_session_and_profile_limits(self):
        self.routine("a", "P0", profile="main,alt")
        p = self.t / "home" / ".claude" / "projects" / "-home-claude-agent-work"
        p.mkdir(parents=True)
        (p / "s.jsonl").write_text("{}\n")
        wt = self.t / "home" / ".claude-alt" / "projects" / "-home-claude-agent-work-wt-a"
        wt.mkdir(parents=True)
        (wt / "s.jsonl").write_text("{}\n")   # a routine worktree is not a person
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a alt"], out)

    def proc(self, pid, exe, cwd, cfg=None, argv1="--print"):
        d = self.t / "proc" / str(pid)
        d.mkdir(parents=True)
        (d / "cmdline").write_bytes(exe.encode() + b"\0" + argv1.encode() + b"\0")
        (d / "environ").write_bytes(b"PATH=/bin\0" + (f"CLAUDE_CONFIG_DIR={cfg}\0".encode() if cfg else b""))
        os.symlink(cwd, d / "cwd")

    def shared_transcript(self):
        # as on the VPS: .claude-alt and .claude-alt2 link their projects folder to .claude/projects
        p = self.t / "home" / ".claude" / "projects" / "-home-claude-agent-work"
        p.mkdir(parents=True)
        (p / "s.jsonl").write_text("{}\n")
        for a in ("alt", "alt2"):
            (self.t / "home" / f".claude-{a}").mkdir()
            os.symlink("../.claude/projects", self.t / "home" / f".claude-{a}" / "projects")

    def test_person_on_alt2_leaves_main_and_alt_free(self):
        # 2026-12-09: the phone session ran on alt2, but the shared projects folder made main and alt read busy too
        self.routine("a", "P0")
        self.routine("b", "P1")
        self.shared_transcript()
        self.proc(10, "/h/.local/share/claude/versions/2.1", "/home/claude-agent/work", "/home/claude-agent/.claude-alt2")
        self.proc(11, "/h/.local/share/claude/versions/2.1", "/home/claude-agent/work/wt/x")   # a routine run on main
        self.proc(12, "/usr/bin/node", "/home/claude-agent/work")   # not claude
        self.proc(13, "/h/.local/bin/claude", "/home/claude-agent/work", argv1="remote-control")   # idle listener on main
        self.proc(14, "/h/.local/bin/claude", "/home/claude-agent", "/home/claude-agent/.claude-alt", argv1="daemon")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "b alt"], out)
        self.assertIn("alt2: interactive session", out)

    def test_fresh_transcript_with_no_readable_process_blocks_all(self):
        self.routine("a", "P0")
        self.shared_transcript()
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)

    def test_account_probe_in_tmp_is_not_a_person(self):
        # T-106/T-107 (2026-12-09): account-check's `claude -p` probe runs in /tmp and wrote a transcript there every tick, so
        # every account read "interactive session 0 min ago" and nothing started
        self.routine("a", "P0", profile="main")
        p = self.t / "home" / ".claude" / "projects" / "-tmp"
        p.mkdir(parents=True)
        (p / "probe.jsonl").write_text("{}\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)

    def test_agent_setup_first_within_priority_and_skips(self):
        self.routine("older", "P1", updated="2026-11-01T00:00Z")
        self.routine("agent-setup", "P1", updated="2026-12-07T00:00Z")
        self.routine("supervisor", "P0")
        self.routine("timer-only", "P0", dispatch=0)
        self.env["DISPATCH_SLOTS"] = "1"
        starts, _ = self.run_dispatch()
        self.assertEqual(starts, ["agent-setup main"])

    def test_all_out_one_notice_with_earliest_reset(self):
        self.routine("a", "P0")
        want = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=200)
                + datetime.timedelta(hours=5)).strftime("%H:%M")
        self.ledger(*({"run": a, "start": iso(m + 5), "end": iso(m), "account": a, "result": "failed:limit"}
                      for a, m in (("main", 60), ("alt", 200), ("alt2", 10))))
        for _ in range(2):
            starts, out = self.run_dispatch()
        self.assertEqual(starts, [])
        sent = (self.t / "sent").read_text()
        self.assertEqual(sent.count("All 3 Claude accounts are out of usage"), 1, sent)   # once per day
        self.assertIn(f"~{want} UTC", sent)   # alt, the oldest limit hit, resets first

    def test_newer_ok_after_limit_frees_the_account(self):
        self.routine("a", "P0", profile="main")
        self.ledger({"run": "x", "start": iso(65), "end": iso(60), "account": "main", "result": "failed:limit"},
                    {"run": "y", "start": iso(10), "end": iso(10), "account": "main", "result": "done",
                     "routine": "account-check"})
        starts, _ = self.run_dispatch()
        self.assertEqual(starts, ["a main"])

    def test_dead_run_rows_freed_and_restarted_on_another_account(self):
        self.routine("a")   # its row is HELD by the dead run: nothing ready yet
        (self.t / "next" / "a.after").write_text(json.dumps(
            {"next": {"kind": "LEFTOVER", "task": "T-1"}, "new": [], "leftover": [{"task": "T-1", "priority": "P1", "updated": ""}]}))
        self.ledger({"run": "abc12345", "routine": "a", "tasks": ["T-1"], "start": iso(50), "end": iso(5), "account": "main",
                     "result": "failed:limit"},
                    {"run": "old11111", "routine": "a", "tasks": ["T-1"], "start": iso(500), "end": iso(400), "account": "alt",
                     "result": "failed:limit"},
                    {"run": "ok222222", "routine": "a", "tasks": ["T-1"], "start": iso(50), "end": iso(5), "account": "alt2",
                     "result": "done"})
        starts, out = self.run_dispatch()
        self.assertEqual((self.t / "next" / "freed.log").read_text(), "free-run abc12345 --why failed:limit --project a\n")
        self.assertEqual(len(starts), 1, out)
        self.assertNotEqual(starts[0].split()[1], "main", out)
        self.run_dispatch()
        self.assertEqual(len((self.t / "next" / "freed.log").read_text().splitlines()), 1)   # once per run

    def test_short_queue_gets_a_plan_run(self):
        self.routine("a", "P1")   # 1 ready row (< 3)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)   # no project-plan conf: no plan run
        (self.t / "starts").unlink()
        (self.t / "conf" / "project-plan.conf").write_text("PROFILE=main,alt,alt2\nREPO=x\nDISPATCH=arg\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "project-plan alt a"], out)

    def plan_setup(self):
        self.routine("a", "P1")
        (self.t / "conf" / "project-plan.conf").write_text("PROFILE=main,alt,alt2\nREPO=x\nDISPATCH=arg\n")

    def plan_row(self, minutes_ago, tokens=1000, result="done", run="p1", arg="a"):
        return {"run": run, "routine": "project-plan", "arg": arg, "start": iso(minutes_ago),
                "end": iso(minutes_ago - 10) if result else None, "account": "alt", "tokens_in": tokens, "result": result}

    def plans(self):
        starts, out = self.run_dispatch()
        if (self.t / "starts").exists():
            (self.t / "starts").unlink()
        return [x for x in starts if x.startswith("project-plan")], out

    def test_plan_at_most_once_per_three_days(self):
        """2026-12-16 audit: 17 plan runs in 7 days found 0 ready rows (~4M ledger tokens a day)."""
        self.plan_setup()
        self.ledger(self.plan_row(26 * 60))   # a real plan run of project a a day ago
        plans, out = self.plans()
        self.assertEqual(plans, [], out)
        self.assertIn("project-plan a: last plan run 26 h ago", out)
        self.ledger(self.plan_row(26 * 60, arg="other"))   # another project's plan run does not count for a
        self.assertEqual(self.plans()[0], ["project-plan alt a"])

    def test_a_card_sent_back_is_repaired_before_the_three_days(self):
        self.plan_setup()
        mk = self.t / "build" / "planner" / "a.T-9"; mk.parent.mkdir(parents=True); mk.write_text("back")
        self.ledger(self.plan_row(26 * 60))
        plans, out = self.plans()
        self.assertEqual(plans, ["project-plan alt a"], out)
        self.ledger(self.plan_row(26 * 60), self.plan_row(60, run="p2"))   # just tried: not again within 3 h
        self.assertEqual(self.plans()[0], [])
        os.utime(mk, (time.time() - 30 * 3600,) * 2)   # sent back before the last plan run: that run has seen it
        self.ledger(self.plan_row(26 * 60))
        self.assertEqual(self.plans()[0], [])

    def test_sent_back_cards_do_not_wait_a_day_and_are_never_forgotten(self):
        """T-322: a card sent back just after a plan run waited 20 h, and one that run did not get to waited for ever."""
        self.plan_setup_conf()
        self.build_lane("a", 4)
        mk = self.t / "build" / "planner" / "a.T-n1"; mk.parent.mkdir(parents=True); mk.write_text("back")
        def planned(run_h, back_h):
            os.utime(mk, (time.time() - back_h * 3600,) * 2)
            self.ledger(self.plan_row(run_h * 60, run=f"p{run_h}-{back_h}"))
            return bool(self.plans()[0])
        self.assertFalse(planned(2, 1)); self.assertTrue(planned(4, 1))       # sent back since the run: after 3 h
        self.assertFalse(planned(4, 30)); self.assertTrue(planned(21, 30))    # the run left it as it was: after 20 h
        self.build_lane("a", 4, updated=iso(60))
        self.assertFalse(planned(21, 30))                                     # its card changed since: builders have it

    def stuck_plan(self, last_h, group="blocked", **kw):
        """Does a plan run start for a lane with enough ready rows and this one stuck row, `last_h` hours after the last plan run?"""
        self.build_lane("a", 4)
        p = self.t / "next" / "a.json"
        d = json.loads(p.read_text())
        d[group] = [{"task": "T-b", "status": "Blocked", "updated": "2026-12-01T00:00Z", "asked": "", "answered": "", "blocker": "", **kw}]
        p.write_text(json.dumps(d))
        self.ledger(*([self.plan_row(last_h * 60, run=f"p{last_h}")] if last_h else []))
        return bool(self.plans()[0])

    def test_a_stuck_row_starts_the_lead(self):
        """T-339: nobody acted on a blocked row or on his reply until the queue ran short."""
        self.plan_setup_conf()
        ask = "needs founder: buy the plan?"
        self.assertTrue(self.stuck_plan(4, blocker="the test server is down", updated=iso(60)))     # blocked since the last run
        self.assertFalse(self.stuck_plan(2, blocker="the test server is down", updated=iso(60)))    # never twice within 3 h
        self.assertTrue(self.stuck_plan(4, blocker=ask, updated=iso(60)))                           # he asked something back
        self.assertFalse(self.stuck_plan(4, blocker=ask, updated=iso(4 * 60 - 5)))                  # that run asked it itself
        self.assertFalse(self.stuck_plan(21, blocker=ask))                                          # still his to answer
        self.assertTrue(self.stuck_plan(21, blocker="the test server is down"))                     # looked at again after 20 h
        self.assertTrue(self.stuck_plan(0, blocker=ask))                                            # no lead has seen it yet

    def test_an_answered_row_that_is_still_not_ready_starts_the_lead(self):
        self.plan_setup_conf()
        reason = "waits on a decision ('founder answer')"
        self.assertTrue(self.stuck_plan(4, "notready", status="Not started", answered=iso(60), reason=reason))
        self.assertFalse(self.stuck_plan(4, "notready", status="Not started", answered="", updated=iso(60), reason=reason))
        self.assertFalse(self.stuck_plan(4, "notready", status="Not started", answered=iso(60), reason="depends on T-1"))

    def test_a_card_the_builder_would_refuse_starts_the_lead(self):
        """T-395: with 4 ready rows no repair ran, so thin cards waited for a person to read `tracker next`."""
        self.plan_setup_conf()
        self.assertTrue(self.stuck_plan(4, "needs_brief", status="Not started", updated=iso(60), missing=["Boundaries"]))
        self.assertFalse(self.stuck_plan(2, "needs_brief", status="Not started", updated=iso(60), missing=["Boundaries"]))

    def test_plan_only_when_the_tracker_changed(self):
        self.plan_setup()
        self.ledger(self.plan_row(4 * 1440))   # ended 4 days ago: the first tick records the tracker as it is now
        plans, out = self.plans()
        self.assertEqual(plans, [], out)
        self.assertIn("tracker unchanged since the last plan run", out)
        self.assertEqual(self.plans()[0], [])   # still unchanged
        nxt = json.loads((self.t / "next" / "a.json").read_text())
        nxt["new"].append({"task": "T-new", "status": "Not started", "priority": "P2"})   # a card was added
        (self.t / "next" / "a.json").write_text(json.dumps(nxt))
        self.assertEqual(self.plans()[0], ["project-plan alt a"])

    def build_lane(self, name, ready, updated="2026-12-01T00:00Z"):
        """A build-task lane (RUNNER=build-task) with `ready` ready rows."""
        (self.t / "conf" / f"{name}.conf").write_text(f"PROFILE=main,alt,alt2\nREPO={name}\nTRACKER_REPO=o/t\nDISPATCH=1\nRUNNER=build-task\n")
        rows = [{"task": f"T-n{i}", "priority": "P1", "updated": updated, "doc": ""} for i in range(ready)]
        (self.t / "next" / f"{name}.json").write_text(json.dumps(
            {"next": {"kind": "NEW", "task": rows[0]["task"]} if rows else {"kind": "NONE"}, "new": rows, "leftover": []}))

    def test_build_task_lane_is_planned_for_but_never_built_by_dispatch(self):
        self.plan_setup_conf()
        self.build_lane("a", 2)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["project-plan main a"], out)   # a plan run, and no build start for the lane
        self.assertIn("a: skipped, runner is build-task", out)

    def test_build_task_lane_counts_every_ready_row(self):
        self.plan_setup_conf()
        self.build_lane("a", 3)
        self.assertEqual(self.run_dispatch()[0], [])
        self.build_lane("a", 0)
        self.assertEqual(self.run_dispatch()[0], ["project-plan main a"])

    def test_build_task_lane_switched_off_or_paused_is_not_planned(self):
        self.plan_setup_conf()
        self.build_lane("a", 2)
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "PAUSED=1\n")
        self.assertEqual(self.run_dispatch()[0], [])

    def plan_setup_conf(self):
        (self.t / "conf" / "project-plan.conf").write_text("PROFILE=main,alt,alt2\nREPO=x\nDISPATCH=arg\n")

    def test_other_lanes_keep_the_three_day_rule(self):
        self.plan_setup()
        self.ledger(self.plan_row(7 * 60))
        plans, out = self.plans()
        self.assertEqual(plans, [], out)
        self.assertIn("next after 3 days", out)

    def test_dead_plan_start_does_not_use_the_slot(self):
        """2026-12-16: the plan marker was written on exit 0 even when the run died at once on a disabled account."""
        self.plan_setup()
        self.ledger(self.plan_row(30, tokens=None, result="blocked:login"))   # ended with no tokens: never really ran
        self.assertEqual(self.plans()[0], ["project-plan alt2 a"])   # alt sits out its login failure
        self.ledger(self.plan_row(30, tokens=None, result=None))   # still open: counts until it ends
        self.assertEqual(self.plans()[0], [])
        self.assertFalse(any(p.name.startswith("dispatch-plan-a-") for p in (self.t / "state").glob("*")))   # no day marker

    def test_org_disabled_account_out_for_24_hours(self):
        """2026-12-16: main and alt2 answered "organization has disabled" since 12-14 20:44Z; dispatch retried each hourly."""
        self.routine("a", "P1", profile="main,alt")
        why = "Your organization has disabled Claude subscription access for Claude Code"
        self.ledger({"run": "d", "start": iso(180), "end": iso(180), "account": "main", "result": "blocked:access", "why": why},
                    {"run": "c", "start": iso(600), "end": iso(600), "account": "alt", "result": "failed:auth",
                     "routine": "account-check", "why": "OAuth token has expired"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("main: unusable (blocked:access, 3 h ago)", out)
        self.assertIn("alt: unusable (failed:auth, 10 h ago)", out)
        # a passing account-check clears it early; a plain auth failure keeps its 1 h window
        self.ledger({"run": "d", "start": iso(180), "end": iso(180), "account": "main", "result": "blocked:access", "why": why},
                    {"run": "k", "start": iso(60), "end": iso(60), "account": "main", "result": "done", "routine": "account-check"},
                    {"run": "e", "start": iso(120), "end": iso(120), "account": "alt", "result": "failed:auth"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)
        (self.t / "starts").unlink()
        self.ledger({"run": "d", "start": iso(25 * 60), "end": iso(25 * 60), "account": "main", "result": "failed:auth",
                     "routine": "account-check", "why": why})
        self.assertEqual(self.run_dispatch()[0], ["a main"])   # past 24 h: free again

    def test_unknown_account_check_does_not_clear_dead_or_limit_block(self):
        """T-141: an inconclusive account-check (failed:unknown) must not end a 24 h unusable-account or 5 h limit bench early."""
        self.routine("a", "P1", profile="main,alt,alt2")
        self.ledger(
            {"run": "d", "start": iso(180), "end": iso(180), "account": "main", "result": "blocked:login",
             "why": "org disabled Claude subscription access"},
            {"run": "u", "start": iso(30), "end": iso(30), "account": "main", "result": "failed:unknown",
             "routine": "account-check", "why": "timeout"},
            {"run": "c", "start": iso(120), "end": iso(120), "account": "alt", "result": "failed:auth",
             "routine": "account-check", "why": "OAuth token has expired"},
            {"run": "v", "start": iso(30), "end": iso(30), "account": "alt", "result": "failed:unknown",
             "routine": "account-check", "why": "529 overloaded"},
            {"run": "l", "start": iso(60), "end": iso(60), "account": "alt2", "result": "failed:limit",
             "why": "hit your session limit"},
            {"run": "w", "start": iso(20), "end": iso(20), "account": "alt2", "result": "failed:unknown",
             "routine": "account-check", "why": "timeout"},
        )
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("main: unusable (blocked:login, 3 h ago)", out)
        self.assertIn("alt: unusable (failed:auth, 2 h ago)", out)
        self.assertIn("alt2: limit hit 60 min ago", out)

    def leftover(self, name, task="T-1", pr="", updated="2026-12-01T00:00Z", answered=""):
        self.routine(name)
        (self.t / "next" / f"{name}.json").write_text(json.dumps(
            {"next": {"kind": "LEFTOVER", "task": task}, "new": [],
             "leftover": [{"task": task, "priority": "P1", "updated": updated, "answered": answered, "pr": pr, "status": "Building"}]}))

    def test_leftover_whose_last_run_ended_blocked_cools_12_hours(self):
        """2026-12-16 audit: agent-setup re-claimed T-142 6 times; bh-client 16 runs, 179M ledger tokens on one blocker."""
        self.leftover("a")
        row = {"run": "r", "routine": "a", "tasks": ["T-1"], "start": iso(200), "end": iso(120), "account": "alt",
               "result": "blocked:needs-you", "why": "Vercel check needs a seat"}
        self.ledger(row)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("a: T-1 waits until", out)
        self.assertIn("its last run ended blocked:needs-you (Vercel check needs a seat)", out)
        for change in ({"end": iso(13 * 60)},                      # 12 h passed
                       {"result": "blocked:limit"},                # the account ran out, not the task: next account
                       {"routine": "b"}):                          # another routine's T-1
            with self.subTest(change):
                (self.t / "starts").unlink(missing_ok=True)
                self.ledger({**row, **change})
                self.assertEqual(self.run_dispatch()[0], ["a main"])
        # the card changed after the run (someone answered it): start
        (self.t / "starts").unlink()
        self.leftover("a", updated=iso(30))
        self.ledger(row)
        self.assertEqual(self.run_dispatch()[0], ["a main"])
        # a real leftover has an empty Updated; `tracker unblock` stamps Answered (2026-12-16, T-116 kept cooling after its unblock)
        (self.t / "starts").unlink()
        self.leftover("a", updated="", answered=iso(30))
        self.ledger(row)
        self.assertEqual(self.run_dispatch()[0], ["a main"])
        (self.t / "starts").unlink(missing_ok=True)
        self.leftover("a", updated="", answered=iso(180))   # answered before the blocked run: still cools
        self.ledger(row)
        self.assertEqual(self.run_dispatch()[0], [])

    def test_leftover_with_green_unmerged_pr_waits_for_a_merge(self):
        self.leftover("a", pr="7")
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "CODE_REPO=o/code\n")
        self.ledger({"run": "r", "routine": "a", "tasks": ["T-1"], "start": iso(200), "end": iso(100), "account": "alt",
                     "result": "pr-open"})
        green = {"state": "OPEN", "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}, {"conclusion": "SKIPPED"}]}
        (self.t / "next" / "pr.json").write_text(json.dumps(green))
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("its PR 7 is green and unmerged", out)
        self.assertIn("pr view 7 -R o/code", (self.t / "next" / "gh.log").read_text())
        for pr in ({**green, "statusCheckRollup": [{"conclusion": "FAILURE"}]}, {**green, "statusCheckRollup": []},
                   {**green, "state": "MERGED"}):
            with self.subTest(pr):
                (self.t / "starts").unlink(missing_ok=True)
                (self.t / "next" / "pr.json").write_text(json.dumps(pr))
                self.assertEqual(self.run_dispatch()[0], ["a main"])
        (self.t / "starts").unlink()
        (self.t / "next" / "pr.json").unlink()   # gh fails: start as before
        self.assertEqual(self.run_dispatch()[0], ["a main"])

    def test_cooling_cli_for_the_sweep(self):
        self.leftover("a")
        self.ledger({"run": "r", "routine": "a", "tasks": ["T-1"], "start": iso(200), "end": iso(120), "result": "blocked:access"})
        nxt = (self.t / "next" / "a.json").read_text()
        cli = lambda inp: subprocess.run([str(DISPATCH), "--cooling", "a", str(self.t / "conf" / "a.conf")], input=inp,
                                         env=self.env, capture_output=True, text=True)
        p = cli(nxt)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("T-1 waits until", p.stdout)
        self.assertEqual(cli('{"next":{"kind":"NEW","task":"T-2"}}').returncode, 0)
        self.assertEqual(cli("not json").returncode, 2)   # cannot answer: the sweep starts as before

    def test_sweep_skips_a_lane_whose_leftovers_all_wait_on_ci(self):
        self.leftover("a", pr="#7")
        c = self.t / "conf" / "a.conf"
        c.write_text(c.read_text() + "CODE_REPO=o/code\n")
        watch = self.t / "watch"
        watch.mkdir()
        self.env["PR_WATCH_DIR"] = str(watch)
        nxt = json.loads((self.t / "next" / "a.json").read_text())
        run = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [
            {"conclusion": "SUCCESS"}, {"status": "QUEUED", "conclusion": ""}, {"state": "PENDING"}]}

        def cli(pr=run, state="pending", d=nxt):
            (self.t / "next" / "pr.json").write_text(json.dumps(pr))
            (watch / "o_code-7.json").write_text(json.dumps({"state": state}))
            return subprocess.run([str(DISPATCH), "--cooling", "a", str(c)], input=json.dumps(d), env=self.env, capture_output=True, text=True)
        p = cli()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("every leftover waits on CI and pr-watch merges it (#7)", p.stdout)
        rollup = lambda *c: {**run, "statusCheckRollup": [{"conclusion": x} for x in c]}
        other = {**nxt, "leftover": nxt["leftover"] + [{"task": "T-2", "pr": ""}]}
        for why, kw in {"a red check": {"pr": rollup("FAILURE", "")}, "nothing running": {"pr": rollup("FAILURE")},
                        "a conflict": {"pr": {**run, "mergeable": "CONFLICTING"}}, "merged": {"pr": {**run, "state": "MERGED"}},
                        "handed back": {"state": "noted"}, "a leftover with no PR": {"d": other}}.items():
            with self.subTest(why):
                self.assertEqual(cli(**kw).returncode, 0)
        cli()
        (watch / "o_code-7.json").unlink()   # nobody would merge it: a lead must look
        self.assertEqual(subprocess.run([str(DISPATCH), "--cooling", "a", str(c)], input=json.dumps(nxt), env=self.env, text=True).returncode, 0)

    def test_github_refusing_pushes_starts_nothing(self):
        """2026-12-16: GitHub refused every push from 00:18Z; six runs did their work (24M ledger tokens) and landed no PR."""
        self.routine("a", "P0")
        self.routine("b", "P1")
        (self.t / "next" / "canary").write_text("email_unverified\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("a: T-a P0 waits, GitHub refuses pushes (email_unverified)", out)
        self.assertIn("--routine a --project a", (self.t / "next" / "canary.log").read_text())
        (self.t / "conf" / "b.conf").write_text((self.t / "conf" / "b.conf").read_text() + "PUSH_CHECK=0\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["b main"], out)   # PUSH_CHECK=0: a routine that never pushes is not held back
        (self.t / "starts").unlink()
        (self.t / "conf" / "b.conf").write_text((self.t / "conf" / "b.conf").read_text().replace("PUSH_CHECK=0\n", ""))
        (self.t / "next" / "canary").write_text("ok\n")
        self.assertEqual(self.run_dispatch()[0], ["a main", "b alt"])
        (self.t / "starts").unlink()
        self.env["DISPATCH_CANARY"] = str(self.t / "no-such-canary")   # not installed: start as before
        self.assertEqual(self.run_dispatch()[0], ["a main", "b alt"])

    def test_dry_run_starts_nothing(self):
        self.routine("a", "P0")
        starts, out = self.run_dispatch("--dry-run")
        self.assertEqual(starts, [])
        self.assertIn("would start a on main for T-a P0", out)

    def test_merge_path_blocks_new_but_allows_leftover_and_other_projects(self):
        """T-186: a project whose PRs cannot merge gets no NEW builder; LEFTOVER fixers and other projects still start."""
        mp = self.t / "merge-path"
        mp.write_text(
            '#!/bin/bash\n'
            'echo "$*" >>"$FAKE_NEXT/mp.log"\n'
            'if echo "$*" | grep -q -- "--routine a "; then\n'
            '  echo "5 open PRs wait to merge"\n'
            '  exit 2\n'
            'fi\n'
            'echo ok\n'
        )
        mp.chmod(0o755)
        self.env["DISPATCH_MERGE_PATH"] = str(mp)
        self.routine("a", "P0")
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "CODE_REPO=o/a\n")
        self.routine("b", "P1")
        (self.t / "conf" / "b.conf").write_text((self.t / "conf" / "b.conf").read_text() + "CODE_REPO=o/b\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["b main"], out)
        self.assertIn("a: T-a P0 waits, merge path blocked (5 open PRs wait to merge)", out)
        self.assertIn("--routine a --repo o/a", (self.t / "next" / "mp.log").read_text())
        # --dry-run passes --dry-run to merge-path-check
        (self.t / "starts").unlink()
        (self.t / "next" / "mp.log").unlink()
        starts, out = self.run_dispatch("--dry-run")
        self.assertEqual(starts, [])
        self.assertIn("a: T-a P0 waits, merge path blocked (5 open PRs wait to merge)", out)
        self.assertIn("would start b on main for T-b P1", out)
        self.assertIn("--dry-run", (self.t / "next" / "mp.log").read_text())
        # LEFTOVER on the same blocked project still starts and never calls merge-path-check
        (self.t / "next" / "mp.log").unlink()
        self.leftover("a", task="T-9")
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "CODE_REPO=o/a\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "b alt"], out)   # same priority: name order
        mp_log = (self.t / "next" / "mp.log").read_text()
        self.assertNotIn("--routine a ", mp_log)
        # MERGE_CHECK=0 skips the check for NEW too
        (self.t / "starts").unlink()
        self.routine("a", "P0")
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "CODE_REPO=o/a\nMERGE_CHECK=0\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "b alt"], out)

    def test_one_account_from_claude_profiles(self):
        """T-163: CLAUDE_PROFILES with one claude account (plus an agy one) dispatches only on that claude account."""
        self.env["CLAUDE_PROFILES"] = "main g1:agy"
        self.routine("a", "P0", profile="main")
        self.routine("b", "P1", profile="main,alt")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)
        self.assertIn("b: T-b P1 waits, no free account", out)
        (self.t / "starts").unlink()
        self.ledger({"run": "x", "start": iso(30), "end": iso(20), "account": "main", "result": "failed:limit"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        sent = (self.t / "sent").read_text()
        self.assertIn("All 1 Claude account is out of usage", sent)
        self.assertNotIn("All 3", sent)
        self.assertEqual((self.t / "sent.kinds").read_text().strip(), "log")

    def test_build_task_runner_is_skipped_while_claude_runs(self):
        self.routine("a", "P0")
        self.routine("b", "P1")
        (self.t / "conf" / "a.conf").write_text((self.t / "conf" / "a.conf").read_text() + "GATE='bash t.sh'\n")
        subprocess.run([str(DISPATCH.parent / "routine-switch"), "runner", "a", "build-task"],
                       env=self.env, check=True, capture_output=True)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["b main"], out)
        self.assertIn("a: skipped, runner is build-task", out)

    def test_open_blocked_access_card_with_no_ready_rows_starts_nothing(self):
        """T-141: a project whose only open work waits on a founder access ask gets no lead or plan run and no ledger row."""
        self.plan_setup_conf()
        self.routine("oplify-admin")
        card = {"task": "T-4", "title": "Add production server secrets", "status": "Blocked",
                "blocker": "needs founder: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets",
                "class": "access", "asked": iso(120), "answered": "", "updated": iso(60)}
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(
            {"next": {"kind": "NONE"}, "new": [], "leftover": [], "blocked": [card],
             "notready": [{"task": "T-5", "status": "Not started", "reason": "blocked by T-4"}]}))
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("oplify-admin: only open work waits on founder access ask T-4: no lead needed", out)
        self.assertFalse((self.t / "runs.jsonl").exists())

        # No class field on an older card: access keywords still match; answered ask or non-access ask still starts.
        legacy = {**card, "class": ""}
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(
            {"next": {"kind": "NONE"}, "new": [], "leftover": [], "blocked": [legacy], "notready": []}))
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("T-4", out)

        # Ready work on the same project is not suppressed by the open access card.
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(
            {"next": {"kind": "NEW", "task": "T-9"},
             "new": [{"task": "T-9", "priority": "P1", "updated": iso(10)}],
             "leftover": [], "blocked": [card], "notready": []}))
        self.assertEqual(self.run_dispatch()[0], ["oplify-admin main", "project-plan alt oplify-admin"])

        # An answered access card lets the lead run again.
        (self.t / "starts").unlink()
        answered = {**card, "answered": iso(10)}
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(
            {"next": {"kind": "NONE"}, "new": [], "leftover": [], "blocked": [answered], "notready": []}))
        self.assertEqual(self.run_dispatch()[0], ["project-plan main oplify-admin"])

        # An unanswered non-access ask still starts the lead when no lead has seen it yet.
        (self.t / "starts").unlink()
        money = {**card, "task": "T-6", "blocker": "needs founder: buy the plan?", "class": "money"}
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(
            {"next": {"kind": "NONE"}, "new": [], "leftover": [], "blocked": [money], "notready": []}))
        self.assertEqual(self.run_dispatch()[0], ["project-plan main oplify-admin"])

    def test_leftover_waiting_on_open_access_card_skips_after_cooldown(self):
        """T-141: after the 12 h cooldown expires, a leftover waiting on an open founder access ask still skips in dispatch and --cooling."""
        self.leftover("oplify-admin", task="T-88", pr="#71")
        card = {"task": "T-4", "title": "Add production deploy secrets", "status": "Blocked",
                "blocker": "needs founder: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets",
                "class": "access", "asked": iso(48 * 60), "answered": "", "updated": iso(48 * 60)}
        nxt = {"next": {"kind": "LEFTOVER", "task": "T-88"}, "new": [], "blocked": [card],
               "leftover": [{"task": "T-88", "priority": "P1", "updated": "", "answered": "", "pr": "#71", "status": "Building"}]}
        (self.t / "next" / "oplify-admin.json").write_text(json.dumps(nxt))
        # Last run ended 24 h ago (past COOL_HOURS=12) on the same PROD_EC2_* ask.
        self.ledger({"run": "r1", "routine": "oplify-admin", "tasks": ["T-88"],
                     "start": iso(25 * 60), "end": iso(24 * 60), "account": "alt",
                     "result": "blocked:access", "why": "PR #85 merged; promotion #71 waits on prod secrets"})
        starts, out = self.run_dispatch()
        self.assertEqual(starts, [], out)
        self.assertIn("oplify-admin: only open work waits on founder access ask T-4: no lead needed", out)
        # --cooling (routine-sweep) skips the leftover for the same reason.
        p = subprocess.run([str(DISPATCH), "--cooling", "oplify-admin", str(self.t / "conf" / "oplify-admin.conf")],
                           input=json.dumps(nxt), env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("only open work waits on founder access ask T-4: no lead needed", p.stdout)
        # A different access ask on the same leftover is NOT suppressed.
        self.ledger({"run": "r2", "routine": "oplify-admin", "tasks": ["T-88"],
                     "start": iso(25 * 60), "end": iso(24 * 60), "account": "alt",
                     "result": "blocked:access", "why": "needs Vercel team access"})
        self.assertEqual(self.run_dispatch()[0], ["oplify-admin main"])


if __name__ == "__main__":
    unittest.main()
