#!/usr/bin/env python3
"""routines/bin/routine-dispatch against fake confs, a fake tracker, a fake ledger and a fake claude-routine. No network.
Usage: python3 routines/tests/test_routine_dispatch.py"""
import datetime
import json
import os
import subprocess
import tempfile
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
        (t / "notify").write_text('#!/bin/bash\necho "$1" >>"$FAKE_SENT"\n')
        for f in ("tracker", "start", "notify"):
            (t / f).chmod(0o755)
        self.env = dict(os.environ, DISPATCH_CONF_DIR=str(t / "conf"), RUNS_FILE=str(t / "runs.jsonl"),
                        DISPATCH_HOME=str(t / "home"), DISPATCH_TRACKER=str(t / "tracker"),
                        DISPATCH_START=str(t / "start"), DISPATCH_SLOTS="2", DISPATCH_RUNS="true", DISPATCH_STATE=str(t / "state"), DISPATCH_NOTIFY=str(t / "notify"), FAKE_NEXT=str(t / "next"),
                        FAKE_STARTS=str(t / "starts"), FAKE_SENT=str(t / "sent"), DISPATCH_PROC=str(t / "proc"))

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

    def test_limit_skipped_until_reset(self):
        self.routine("a", "P1")
        self.ledger({"run": "x", "start": iso(400), "end": iso(360), "account": "main", "result": "failed:limit"},
                    {"run": "y", "start": iso(100), "end": iso(90), "account": "alt", "result": "blocked:limit"})
        starts, _ = self.run_dispatch()
        self.assertEqual(starts, ["a main"])   # main's limit is past the 5 h window, alt's is not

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
        self.ledger(*({"run": a, "start": iso(m + 5), "end": iso(m), "account": a, "result": "failed:limit"}
                      for a, m in (("main", 60), ("alt", 200), ("alt2", 10))))
        for _ in range(2):
            starts, out = self.run_dispatch()
        self.assertEqual(starts, [])
        sent = (self.t / "sent").read_text()
        self.assertEqual(sent.count("All 3 Claude accounts are out of usage"), 1, sent)   # once per day
        want = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=200)
                + datetime.timedelta(hours=5)).strftime("%H:%M")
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

    def test_short_queue_gets_one_plan_run_a_day(self):
        self.routine("a", "P1")   # 1 ready row (< 3)
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)   # no project-plan conf: no plan run
        (self.t / "starts").unlink()
        (self.t / "conf" / "project-plan.conf").write_text("PROFILE=main,alt,alt2\nREPO=x\nDISPATCH=arg\n")
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main", "project-plan alt a"], out)
        (self.t / "starts").unlink()
        starts, out = self.run_dispatch()
        self.assertEqual(starts, ["a main"], out)   # once a day per project

    def test_dry_run_starts_nothing(self):
        self.routine("a", "P0")
        starts, out = self.run_dispatch("--dry-run")
        self.assertEqual(starts, [])
        self.assertIn("would start a on main for T-a P0", out)


if __name__ == "__main__":
    unittest.main()
