#!/usr/bin/env python3
"""routines/bin/runs against fake job folders and a fake gh. No network, no tokens.
Usage: python3 routines/tests/test_runs.py"""
import datetime
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNS = Path(__file__).resolve().parent.parent / "bin" / "runs"


def iso(minutes_ago=0):
    t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        (self.t / "bin").mkdir()
        # fake gh: `gh pr view <url> --json state` answers from the url's last path part
        gh = self.t / "bin" / "gh"
        gh.write_text('#!/bin/bash\nu=$3; case ${u##*/} in 1) s=MERGED;; 2) s=OPEN;; 3) s=CLOSED;; *) exit 1;; esac\n'
                      '[ -f "$FAKE_MERGED" ] && s=MERGED\necho "{\\"state\\":\\"$s\\"}"\n')
        gh.chmod(0o755)
        if not shutil.which("timeout"):   # macOS has none; the VPS and CI do
            (self.t / "bin" / "timeout").write_text('#!/bin/bash\nshift; exec "$@"\n')
            (self.t / "bin" / "timeout").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.t / 'bin'}:{os.environ['PATH']}",
                        RUNS_FILE=str(self.t / "runs.jsonl"), RUNS_CGROUP=str(self.t / "cg"),
                        FAKE_MERGED=str(self.t / "merged-now"))

    def runs(self, *a):
        p = subprocess.run([str(RUNS), *a], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def rows(self):
        return [json.loads(x) for x in (self.t / "runs.jsonl").read_text().splitlines()]

    def job(self, jid, state, prs=(), idle=120, timeline=(), cmds=(), **extra):
        d = self.t / "jobs" / jid
        d.mkdir(parents=True)
        tr = self.t / f"{jid}.jsonl"
        usage = {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 70, "output_tokens": 5}
        msg = {"id": "m1", "model": "claude-opus-5-5", "usage": usage,
               "content": [{"type": "tool_use", "name": "Bash", "input": {"command": c}} for c in cmds]}
        # the same message is written twice, as real transcripts do: it must count once
        tr.write_text("".join(json.dumps({"timestamp": iso(idle), "type": "assistant", "message": msg}) + "\n" for _ in range(2)))
        sub = self.t / jid / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-a.jsonl").write_text(json.dumps({"timestamp": iso(idle), "message": {"id": "s1", "usage": usage}}) + "\n")
        st = {"state": state, "updatedAt": iso(idle), "linkScanPath": str(tr),
              "children": [{"kind": "pr", "href": f"https://github.com/o/r/pull/{n}"} for n in prs], **extra}
        (d / "state.json").write_text(json.dumps(st))
        if timeline:
            (d / "timeline.jsonl").write_text("".join(json.dumps(s if isinstance(s, dict) else {"state": s}) + "\n" for s in timeline))
        return str(d / "state.json")

    def start(self, jid, state_file, routine="proj", account="alt"):
        self.runs("start", "--routine", routine, "--project", "repo", "--account", account,
                  "--model", "opus", "--job", jid, "--state-file", state_file)

    def result_of(self, jid, *close_args, **job):
        self.start(jid, self.job(jid, **job))
        self.runs("close", *close_args)
        return [r for r in self.rows() if r["run"] == jid][0]

    def test_start_appends_one_open_line(self):
        self.start("a1", str(self.t / "jobs" / "a1" / "state.json"))
        (row,) = self.rows()
        for k in ("start", "end", "routine", "project", "tasks", "account", "model", "tokens_in", "tokens_out", "result", "prs"):
            self.assertIn(k, row)
        self.assertIsNone(row["end"])
        self.assertIsNone(row["result"])
        self.assertNotIn("arg", row)

    def test_start_records_the_dispatch_arg(self):
        """project-plan's row names the project it plans, so routine-dispatch can find the last real plan run per project."""
        self.runs("start", "--routine", "project-plan", "--project", "repo", "--job", "p1", "--state-file", "x", "--arg", "bh-client")
        (row,) = self.rows()
        self.assertEqual(row["arg"], "bh-client")

    def test_each_end_state_gives_its_class(self):
        cases = {
            "merged": dict(state="done", prs=[2, 1]),
            "pr-open": dict(state="done", prs=[2]),
            "idle": dict(state="done", cmds=["tracker next", "git status"]),
            "done": dict(state="done", cmds=["tracker add 'x' --project y"]),
            "blocked:login": dict(state="blocked", needs="run /login for the main account"),
            "blocked:access": dict(state="blocked", needs="give the agent account sudo"),
            "blocked:approval": dict(state="blocked", prs=[2], needs="approve the release PR"),
            "blocked:limit": dict(state="blocked", detail="You've hit your session limit"),
            "blocked:needs-you": dict(state="blocked", needs="restart the Mac worker"),
            "failed:error": dict(state="failed", detail="API Error: 500"),
            "failed:auth": dict(state="failed", detail="OAuth token has expired"),
            # the platform's words on 2026-12-14; read as needs-you, the dispatcher kept picking the dead account
            "blocked:login ": dict(state="blocked", needs="Login reached its time limit · Please run /login"),
            "blocked:login  ": dict(state="blocked", detail="Login reached its time limit"),
            "failed:auth ": dict(state="failed", detail="Login expired"),
            # 2026-12-16: main and alt2 since 12-14 20:44Z; "access" in it made these blocked:access, which nothing blocked
            "blocked:login   ": dict(state="blocked", needs="Your organization has disabled Claude subscription access for "
                                    "Claude Code · Use an Anthropic API key instead, or ask your admin to enable access"),
            "failed:auth  ": dict(state="failed", detail="Your organization has disabled Claude subscription access"),
            "failed:stalled": dict(state="working", idle=600, detail="starting…"),
        }
        for i, (want, job) in enumerate(cases.items()):
            with self.subTest(want):
                row = self.result_of(f"j{i}", **job)
                self.assertEqual(row["result"], want.strip())
                self.assertIsNotNone(row["end"])

    def test_expired_login_message_is_a_login_block_not_needs_you(self):
        # T-142: the CLI says "Login reached its time limit"; it was read as needs-you, so the dispatcher never
        # benched the account and started a dead run on it every 40 min (47 runs, 2026-12-12..14)
        for i, (want, job) in enumerate({
                "blocked:login": dict(state="blocked", needs="Login reached its time limit"),
                "failed:auth": dict(state="failed", detail="Login reached its time limit"),
                "blocked:needs-you": dict(state="blocked", needs="pick a time limit for the refund window"),
                "blocked:approval": dict(state="blocked", needs="is login required for guest checkout? need your decision"),
        }.items()):
            with self.subTest(want):
                self.assertEqual(self.result_of(f"t142-{i}", **job)["result"], want)

    def test_billing_apify_approval_and_org_disabled_do_not_land_in_blocked_access(self):
        # T-141: founder sudo/billing questions, CI/org billing, Apify token rejections, and short "org disabled" wording
        # belong outside blocked:access; genuine missing credentials/permissions stay blocked:access
        for i, (want, job) in enumerate([
            ("blocked:billing", dict(state="blocked", needs="bh-client org billing blocks CI; needs access")),
            ("blocked:billing", dict(state="blocked", needs="GitHub Actions billing / spending limit; token cannot run")),
            ("blocked:billing", dict(state="blocked", needs="bh-client org billing")),
            ("blocked:approval", dict(state="blocked", needs="FounderOS MCP beta install needs sudo decision; 5 tasks waiting")),
            ("blocked:approval", dict(state="blocked", needs="FounderOS beta install needs sudo or a manual run")),
            ("blocked:approval", dict(state="blocked", needs="beta install needs sudo access answer; nothing built")),
            ("blocked:approval", dict(state="blocked", needs="T-12 blocked; nothing ready to build, sudo question open")),
            ("blocked:approval", dict(state="blocked", needs="awaiting founder: T-94 send decision and Gmail/Mac access")),
            ("blocked:approval", dict(state="blocked", needs="approve the billing screen copy")),
            ("blocked:approval", dict(state="blocked", needs="need your decision on past due invoice reminder timing")),
            ("blocked:needs-you", dict(state="blocked", needs="what should the billing screen show for past due invoices?")),
            ("blocked:apify", dict(state="blocked", needs="Apify token rejected")),
            ("blocked:apify", dict(state="blocked", needs="Job sweep failed: Apify API token invalid")),
            ("blocked:login", dict(state="blocked", needs="org disabled Claude subscription access")),
            ("failed:auth", dict(state="failed", detail="org disabled Claude subscription access")),
            ("blocked:access", dict(state="blocked", needs="AWS credentials missing in config files")),
            ("blocked:access", dict(state="blocked", needs="CI artifact delete refused by permissions; 137 past 14 days")),
        ]):
            with self.subTest(f"{i}:{want}"):
                self.assertEqual(self.result_of(f"t141-{i}", **job)["result"], want)

    def test_row_carries_tokens_model_tasks_and_prs(self):
        row = self.result_of("b1", state="done", prs=[1], cmds=["cd /w && tracker claim T-91 --project p", "tracker beat T-91"])
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (200, 10))   # lead once + one subagent message
        self.assertEqual((row["tokens_uncached"], row["tokens_cache_write"], row["tokens_cache_read"], row["requests"]),
                         (20, 40, 140, 2))   # tokens_in split by billing class; two model calls
        self.assertEqual(row["model"], "claude-opus-5-5")
        self.assertEqual(row["tasks"], ["T-91"])
        self.assertEqual(row["prs"], ["https://github.com/o/r/pull/1"])
        self.assertEqual(row["account"], "alt")

    def test_capped_when_lead_calls_reach_the_goal_turn_cap(self):
        def goal(jid, cap):
            tr = self.t / f"{jid}.jsonl"
            rec = {"type": "attachment", "attachment": {"type": "goal_status", "met": True,
                   "condition": f"Build. Done when: the report was sent, or stop after {cap} turns",
                   "reason": "the 'or stop after 1 turns' alternative is not needed"}}
            tr.write_text(tr.read_text() + json.dumps(rec) + "\n")
        sf = self.job("c1", state="done")
        goal("c1", 1)    # one lead model call reaches a cap of 1
        self.start("c1", sf)
        self.runs("close")
        row = [r for r in self.rows() if r["run"] == "c1"][0]
        self.assertTrue(row["capped"])
        self.assertEqual(row["result"], "idle")   # the result keeps its own class
        sf = self.job("c2", state="done")
        goal("c2", 30)   # the judge quotes the clause, the count is far below it: not capped
        self.start("c2", sf)
        self.runs("close")
        self.assertNotIn("capped", [r for r in self.rows() if r["run"] == "c2"][0])

    def test_missing_state_is_failed_unknown(self):
        self.start("c1", str(self.t / "jobs" / "c1" / "state.json"))
        self.runs("close")
        self.assertIsNone(self.rows()[0]["result"], "a run that just started may not have its state file yet")
        self.runs("close", "--final")
        self.assertEqual(self.rows()[0]["result"], "failed:unknown")

    def test_a_lane_state_file_only_speaks_for_the_build_it_names(self):
        # 2026-12-22: 21 finished builds read as live, so bh-client and bh-morning had no slot
        sf = Path(self.job("lane", state="failed", idle=1, run="b2", result="failed:planner", started_at=iso(60)))
        for jid in ("b0", "b1", "b2"):
            self.start(jid, str(sf))
        lines = self.rows()
        lines[0].update(end=iso(300), result="done")
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
        self.runs("close")
        by = {r["run"]: r for r in self.rows()}
        self.assertEqual((by["b0"]["end"], by["b0"]["result"]), (lines[0]["end"], "done"), "a closed build keeps its result")
        self.assertEqual((by["b1"]["end"], by["b1"]["result"]), (json.loads(sf.read_text())["started_at"], "failed:unknown"))
        self.assertEqual(by["b2"]["result"], "failed:planner", "a build's own result is used, not a guess")
        # the next build of the lane starts: nothing older is reopened
        sf.write_text(json.dumps({"run": "b3", "state": "working", "started_at": iso(1), "updatedAt": iso(1)}))
        self.start("b3", str(sf))
        self.runs("close")
        self.assertEqual([r["run"] for r in self.rows() if r["end"] is None], ["b3"])

    def test_a_finished_build_keeps_its_result_when_a_newer_build_takes_the_lane_file(self):
        # 2026-12-23: 23 merged builds were written as failed:unknown "a newer build holds its state file"
        sf = Path(self.job("lane2", state="working", idle=1, run="n2", started_at=iso(1)))
        res = sf.parent / "results"
        res.mkdir()
        (res / "m1.json").write_text(json.dumps({"run": "m1", "result": "done", "ended_at": iso(30),
                                                 "prs": ["https://github.com/o/r/pull/1"]}))
        (res / "m2.json").write_text(json.dumps({"run": "m2", "result": "done", "ended_at": iso(20),
                                                 "prs": ["https://github.com/o/r/pull/2"]}))
        for jid in ("m1", "m2", "m3"):
            self.start(jid, str(sf))
        self.runs("close")
        by = {r["run"]: r for r in self.rows()}
        self.assertEqual(by["m1"]["result"], "merged")
        self.assertEqual(by["m2"]["result"], "pr-open")
        self.assertEqual(by["m3"]["result"], "failed:unknown", "no result file: still the guess")
        (self.t / "merged-now").write_text("")
        self.runs("close")
        self.assertEqual({r["run"]: r["result"] for r in self.rows()}["m2"], "merged", "a pr-open build is re-checked")

    def test_build_task_rows_never_become_failed_unknown_and_read_unlinked_result_and_tokens(self):
        builds = self.t / "state" / "builds"
        res = builds / "results"
        res.mkdir(parents=True)
        sf = builds / "alpha.json"
        # r1: state file was already unlinked, result file exists with PR #1 (MERGED) and tokens
        (res / "r1.json").write_text(json.dumps({
            "run": "r1", "result": "done", "ended_at": iso(10),
            "prs": ["https://github.com/o/r/pull/1"],
            "tokens_in": 4500, "tokens_out": 300, "model": "claude-sonnet-4-5",
        }))
        # r2: newer build holds state file and r2 has NO result file -> failed:died, never failed:unknown
        sf.write_text(json.dumps({"run": "r9", "state": "working", "started_at": iso(1), "updatedAt": iso(1)}))
        # r3: unlinked state file with NO result file -> failed:died, never failed:unknown
        missing_sf = builds / "beta.json"
        seed = [
            {"run": "r1", "start": iso(30), "end": None, "routine": "alpha", "project": "repo",
             "tasks": ["T-1"], "account": "g1", "harness": "claude", "model": None,
             "tokens_in": None, "tokens_out": None, "result": None, "prs": [], "why": None,
             "state_file": str(missing_sf)},
            {"run": "r2", "start": iso(25), "end": None, "routine": "alpha", "project": "repo",
             "tasks": ["T-2"], "account": "g1", "harness": "agy", "model": None,
             "tokens_in": None, "tokens_out": None, "result": None, "prs": [], "why": None,
             "state_file": str(sf)},
            {"run": "r3", "start": iso(20), "end": None, "routine": "beta", "project": "repo",
             "tasks": ["T-3"], "account": "g2", "harness": "agy", "model": None,
             "tokens_in": None, "tokens_out": None, "result": None, "prs": [], "why": None,
             "state_file": str(missing_sf)},
        ]
        (self.t / "runs.jsonl").write_text("\n".join(json.dumps(r) for r in seed) + "\n")
        self.runs("close", "--final")
        by = {r["run"]: r for r in self.rows()}
        self.assertEqual(by["r1"]["result"], "merged")
        self.assertEqual(by["r1"]["prs"], ["https://github.com/o/r/pull/1"])
        self.assertEqual(by["r1"]["tokens_in"], 4500)
        self.assertEqual(by["r1"]["tokens_out"], 300)
        self.assertEqual(by["r1"]["model"], "claude-sonnet-4-5")
        self.assertNotIn("unknown", by["r2"]["result"])
        self.assertNotIn("unknown", by["r3"]["result"])
        self.assertEqual(by["r2"]["result"], "failed:died")
        self.assertEqual(by["r3"]["result"], "failed:died")

    def test_live_run_stays_open_until_final(self):
        self.start("d1", self.job("d1", state="working", idle=1))
        self.runs("close")
        self.assertIsNone(self.rows()[0]["end"])
        self.runs("close", "--routine", "other", "--final")
        self.assertIsNone(self.rows()[0]["end"], "--routine must not close another routine's run")
        self.runs("close", "--routine", "proj", "--final")
        self.assertEqual(self.rows()[0]["result"], "failed:stalled")

    def test_malformed_timestamp_in_transcript_does_not_mark_live_run_stalled(self):
        sf = self.job("d2", state="working", idle=1, detail="I'll review each PR as it lands.")
        tr = self.t / "d2.jsonl"
        tr.write_text(tr.read_text() + json.dumps({"timestamp": "unknown", "type": "system"}) + "\n")
        self.start("d2", sf)
        self.runs("close")
        row = [r for r in self.rows() if r["run"] == "d2"][0]
        self.assertIsNone(row["end"], "a non-ISO timestamp string must not make a live run look stalled")
        self.assertIsNone(row["result"])

    def test_blocked_access_for_open_card_records_waiting(self):
        """T-141: a run that ends blocked:access for an ask already on an open Blocked card is recorded as blocked:waiting."""
        tr = self.t / "bin" / "tracker"
        tr.write_text('#!/bin/bash\n[ "$1" = list ] && cat "$FAKE_CARDS"\n')
        tr.chmod(0o755)
        cards = self.t / "cards.json"
        self.env["RUNS_TRACKER"] = str(tr)
        self.env["FAKE_CARDS"] = str(cards)
        cards.write_text(json.dumps([
            {"task": "T-4", "title": "Add production server secrets", "status": "Blocked",
             "blocker": "needs founder: add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets",
             "class": "access", "asked": iso(120), "answered": ""},
            {"task": "T-9", "title": "Old answered ask", "status": "Blocked",
             "blocker": "needs founder: add STAGING_SSH_KEY secret",
             "class": "access", "asked": iso(120), "answered": iso(10)},
        ]))
        row = self.result_of("w1", routine="oplify-admin", state="blocked",
                             needs="provide production deploy secrets for oplify-admin (T-4) so PR #63 can ship")
        self.assertEqual(row["result"], "blocked:waiting")
        self.assertEqual(row.get("waits_on"), "T-4")
        self.assertIn("waits on T-4:", row["why"])
        # Matching by shared access terms (no card ID in why) also records waiting.
        row2 = self.result_of("w2", routine="oplify-admin", state="blocked",
                              needs="add PROD_EC2_HOST, PROD_EC2_KEY and PROD_EC2_HOST_KEY secrets")
        self.assertEqual(row2["result"], "blocked:waiting")
        self.assertEqual(row2.get("waits_on"), "T-4")
        # A different ask not on an open card stays blocked:access.
        row3 = self.result_of("w3", routine="oplify-admin", state="blocked",
                              needs="needs Vercel team access")
        self.assertEqual(row3["result"], "blocked:access")
        self.assertNotIn("waits_on", row3)
        # An already-answered card does not hide a fresh blocked:access run.
        row4 = self.result_of("w4", routine="oplify-admin", state="blocked",
                              needs="add STAGING_SSH_KEY secret")
        self.assertEqual(row4["result"], "blocked:access")
        # A previously recorded blocked:waiting row stays blocked:waiting even after the card closes.
        cards.write_text("[]")
        self.runs("close")
        kept = [r for r in self.rows() if r["run"] == "w1"][0]
        self.assertEqual(kept["result"], "blocked:waiting")
        self.assertEqual(kept.get("waits_on"), "T-4")

    def test_working_run_ending_on_api_error_is_not_classified_as_stalled(self):
        for i, (msg, want) in enumerate([
            ("You've hit your session limit · resets 5pm", "failed:limit"),
            ("OAuth token has expired. Please run /login", "failed:auth"),
            ("API Error: 529 overloaded_error", "failed:error"),
        ]):
            with self.subTest(want):
                jid = f"ae{i}"
                sf = self.job(jid, state="working", idle=600, detail="I'll review each PR as it lands.")
                tr = self.t / f"{jid}.jsonl"
                err_rec = {"timestamp": iso(600), "type": "assistant", "isApiErrorMessage": True,
                           "message": {"content": [{"type": "text", "text": msg}]}}
                tr.write_text(tr.read_text() + json.dumps(err_rec) + "\n")
                self.start(jid, sf)
                self.runs("close")
                row = [r for r in self.rows() if r["run"] == jid][0]
                self.assertEqual(row["result"], want)
                self.assertIn(msg[:30], row["why"])
        # Recovered from an earlier API error, then genuinely stalled on a normal turn -> stays failed:stalled
        sf = self.job("ae-rec", state="working", idle=600, detail="I'll review each PR as it lands.")
        tr = self.t / "ae-rec.jsonl"
        tr.write_text(tr.read_text()
                      + json.dumps({"timestamp": iso(610), "type": "assistant", "isApiErrorMessage": True,
                                    "message": {"content": [{"type": "text", "text": "API Error: 529"}]}}) + "\n"
                      + json.dumps({"timestamp": iso(600), "type": "assistant",
                                    "message": {"content": [{"type": "text", "text": "continuing"}]}}) + "\n")
        self.start("ae-rec", sf)
        self.runs("close")
        row = [r for r in self.rows() if r["run"] == "ae-rec"][0]
        self.assertEqual(row["result"], "failed:stalled")
        self.assertEqual(row["why"], "I'll review each PR as it lands.")

    def test_starting_run_without_transcript_is_not_started_and_end_not_before_start(self):
        """T-237: a run stuck on 'starting…' with no transcript turn is failed:not-started (with account-check cause),
        never failed:stalled, and its end time is never earlier than its start (job_stuck slept 30 s before ledger start)."""
        import importlib.machinery
        import importlib.util
        base = datetime.datetime(2026, 12, 26, 16, 14, 0, tzinfo=datetime.timezone.utc)
        fmt = lambda dt: dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        start_ts = fmt(base)
        updated_before = fmt(base - datetime.timedelta(seconds=30))
        updated_after = fmt(base + datetime.timedelta(minutes=10))

        def load_runs(ledger_path, now_ts):
            old_file, old_now = os.environ.get("RUNS_FILE"), os.environ.get("RUNS_NOW")
            os.environ["RUNS_FILE"] = str(ledger_path)
            os.environ["RUNS_NOW"] = now_ts
            try:
                loader = importlib.machinery.SourceFileLoader("runs_t237", str(RUNS))
                mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
                loader.exec_module(mod)
                return mod
            finally:
                if old_file is None:
                    os.environ.pop("RUNS_FILE", None)
                else:
                    os.environ["RUNS_FILE"] = old_file
                if old_now is None:
                    os.environ.pop("RUNS_NOW", None)
                else:
                    os.environ["RUNS_NOW"] = old_now

        def write_state(jid, state="working", detail="starting…", updated=updated_before, link=None, timeline=()):
            d = self.t / "jobs" / jid
            d.mkdir(parents=True, exist_ok=True)
            st = {"state": state, "detail": detail, "updatedAt": updated}
            if link is not None:
                st["linkScanPath"] = str(link)
            (d / "state.json").write_text(json.dumps(st))
            if timeline:
                (d / "timeline.jsonl").write_text("".join(json.dumps(x) + "\n" for x in timeline))
            return str(d / "state.json")

        def ac_row(acct, result, why, hours_ago):
            ts = fmt(base - datetime.timedelta(hours=hours_ago))
            return {"run": f"ac-{acct}-{hours_ago}", "start": ts, "end": ts, "routine": "account-check",
                    "project": "accounts", "account": acct, "model": "haiku", "result": result, "why": why,
                    "tasks": [], "prs": [], "tokens_in": None, "tokens_out": None}

        ledger = self.t / "t237-runs.jsonl"
        ledger.write_text("".join(json.dumps(r) + "\n" for r in [
            # Stale limit (>24h ago) must be ignored for stale_acct
            ac_row("stale", "failed:limit", "old limit", 48),
            # Valid rows within 24h before start
            ac_row("lim", "failed:limit", "You've hit your session limit · resets 5pm", 2),
            ac_row("auth", "failed:auth", "OAuth token has expired. Please run /login", 3),
            ac_row("org", "failed:auth", "Your organization has disabled Claude subscription access", 1),
            ac_row("ok", "done", "ok", 4),
            # Newer-day row (>1 min after start) must NOT overwrite the run's account-check state
            ac_row("lim", "done", "ok", -2),
        ]))

        mod = load_runs(ledger, fmt(base + datetime.timedelta(minutes=50)))
        old_now = os.environ.get("RUNS_NOW")
        os.environ["RUNS_NOW"] = fmt(base + datetime.timedelta(minutes=50))
        try:
            # 1. Direct evaluate(): no linkScanPath, updatedAt 30 s before start, account-check failed:limit
            row = {"run": "ns1", "start": start_ts, "end": None, "routine": "project-plan", "project": "repo",
                   "account": "lim", "state_file": write_state("ns1"), "tasks": [], "prs": [], "result": None}
            out = mod.evaluate(row, True)
            self.assertEqual(out["result"], "failed:not-started")
            self.assertIn("starting…", out["why"])
            self.assertIn("failed:limit", out["why"])
            self.assertNotIn("account-check lim: ok", out["why"], "later-day account-check must not overwrite")
            self.assertGreaterEqual(out["end"], start_ts)
            self.assertEqual(out["end"], start_ts)

            # 2. Direct evaluate(): account-check failed:auth (login)
            row_auth = {**row, "run": "ns2", "account": "auth", "state_file": write_state("ns2", detail="starting...")}
            out_auth = mod.evaluate(row_auth, True)
            self.assertEqual(out_auth["result"], "failed:not-started")
            self.assertIn("failed:auth", out_auth["why"])
            self.assertGreaterEqual(out_auth["end"], start_ts)

            # 3. Direct evaluate(): account-check org-disabled
            row_org = {**row, "run": "ns3", "account": "org", "state_file": write_state("ns3")}
            out_org = mod.evaluate(row_org, True)
            self.assertEqual(out_org["result"], "failed:not-started")
            self.assertIn("org-disabled", out_org["why"])

            # 4. Direct evaluate(): metadata-only transcript (no model turn), account-check ok
            meta_tr = self.t / "ns4.jsonl"
            meta_tr.write_text(json.dumps({"type": "custom-title", "customTitle": "routine: project-plan"}) + "\n")
            row_ok = {**row, "run": "ns4", "account": "ok", "state_file": write_state("ns4", link=meta_tr)}
            out_ok = mod.evaluate(row_ok, True)
            self.assertEqual(out_ok["result"], "failed:not-started")
            self.assertIn("account-check ok: ok", out_ok["why"])
            self.assertGreaterEqual(out_ok["end"], start_ts)

            # 5. Direct evaluate(): no recent account-check (only 48 h old) -> none
            row_stale = {**row, "run": "ns5", "account": "stale", "state_file": write_state("ns5")}
            out_stale = mod.evaluate(row_stale, True)
            self.assertEqual(out_stale["result"], "failed:not-started")
            self.assertIn("account-check stale: none", out_stale["why"])

            # 6. Direct evaluate(): reaper stopped a run still in "starting…" with no transcript
            row_stop = {**row, "run": "ns6", "account": "lim",
                        "state_file": write_state("ns6", state="stopped", detail="stopped",
                                                  timeline=[{"state": "working", "detail": "starting…"}])}
            out_stop = mod.evaluate(row_stop, False)
            self.assertEqual(out_stop["result"], "failed:not-started")
            self.assertGreaterEqual(out_stop["end"], start_ts)

            # 7. updatedAt AFTER start is preserved (not clamped down)
            row_after = {**row, "run": "ns7", "account": "ok",
                         "state_file": write_state("ns7", updated=updated_after)}
            out_after = mod.evaluate(row_after, True)
            self.assertEqual(out_after["result"], "failed:not-started")
            self.assertEqual(out_after["end"], updated_after)

            # 8. Non-starting detail without transcript stays failed:stalled
            row_other = {**row, "run": "ns8", "account": "ok",
                         "state_file": write_state("ns8", detail="starting work on T-42")}
            self.assertEqual(mod.evaluate(row_other, True)["result"], "failed:stalled")

            # 9. End-to-end CLI `runs close --final` clamps end >= start and records account-check cause
            sf_cli = write_state("ns-cli", updated=updated_before)
            cli_rows = [
                ac_row("lim", "failed:limit", "You've hit your session limit", 1),
                {"run": "ns-cli", "start": start_ts, "end": None, "routine": "project-plan", "project": "repo",
                 "account": "lim", "model": "opus", "state_file": sf_cli, "tasks": [], "prs": [],
                 "tokens_in": None, "tokens_out": None, "result": None, "why": None},
            ]
            (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in cli_rows))
            env = dict(self.env, RUNS_NOW=fmt(base + datetime.timedelta(minutes=50)))
            p = subprocess.run([str(RUNS), "close", "--final"], env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            got = [r for r in self.rows() if r["run"] == "ns-cli"][0]
            self.assertEqual(got["result"], "failed:not-started")
            self.assertEqual(got["end"], start_ts)
            self.assertIn("failed:limit", got["why"])

            # 10. Transcript with trailing API error still classifies from the API error
            err_tr = self.t / "ns-err.jsonl"
            err_tr.write_text(json.dumps({
                "timestamp": updated_after, "type": "assistant", "isApiErrorMessage": True,
                "message": {"content": [{"type": "text", "text": "OAuth token has expired. Please run /login"}]},
            }) + "\n")
            row_err = {**row, "run": "ns-err", "account": "ok", "state_file": write_state("ns-err", link=err_tr)}
            self.assertEqual(mod.evaluate(row_err, True)["result"], "failed:auth")

            # 11. Transcript WITH a model turn (usage) and detail "starting…" stays failed:stalled
            sf_turn = self.job("ns-turn", state="working", idle=600, detail="starting…")
            row_turn = {**row, "run": "ns-turn", "account": "lim", "state_file": sf_turn}
            self.assertEqual(mod.evaluate(row_turn, True)["result"], "failed:stalled")
        finally:
            if old_now is None:
                os.environ.pop("RUNS_NOW", None)
            else:
                os.environ["RUNS_NOW"] = old_now

    def test_fresh_blocked_run_waits_for_the_founder(self):
        row = self.result_of("e1", state="blocked", idle=1, needs="approve it")
        self.assertIsNone(row["end"])

    def test_reaper_stop_keeps_the_class_it_had(self):
        self.assertEqual(self.result_of("f1", state="stopped", timeline=["working", "blocked", "stopped"],
                                        needs="approve it")["result"], "blocked:approval")
        self.assertEqual(self.result_of("f2", state="stopped", timeline=["working", "done"])["result"], "idle")
        self.assertEqual(self.result_of("f3", state="stopped", timeline=["working"])["result"], "failed:stalled")

    def test_stopped_run_as_seen_on_the_vps(self):
        # real shape (founderos-app 2026-12-07): state.json says only "stopped"; the reason is in the timeline
        row = self.result_of("r1", state="stopped", detail="stopped", needs=None,
                             timeline=[{"state": "blocked", "detail": "T-12 install needs sudo; blocked on you"}],
                             cmds=['tracker block --project founderos-app T-12 "needs the install"'])
        self.assertEqual((row["result"], row["why"]), ("blocked:access", "T-12 install needs sudo; blocked on you"))
        self.assertEqual(row["tasks"], ["T-12"])
        self.assertEqual(self.result_of("r2", state="done", cmds=["tracker note --project p T-38 'x'"])["result"], "done")

    def test_oom_names_the_unit(self):
        ev = self.t / "cg" / "claude-bgd@alt.service" / "memory.events"
        ev.parent.mkdir(parents=True)
        ev.write_text("oom 0\noom_kill 2\n")
        self.start("g1", self.job("g1", state="failed"))
        ev.write_text("oom 1\noom_kill 3\n")
        self.runs("close")
        self.assertEqual((self.rows()[0]["result"], self.rows()[0]["unit"]), ("failed:oom", "claude-bgd@alt.service"))

    def test_later_merge_updates_the_row_even_after_the_job_is_removed(self):
        sf = self.job("h1", state="done", prs=[2])
        self.start("h1", sf)
        self.runs("close")
        self.assertEqual(self.rows()[0]["result"], "pr-open")
        os.remove(sf)
        (self.t / "merged-now").touch()
        self.runs("close")
        self.assertEqual(self.rows()[0]["result"], "merged")
        self.assertEqual(len(self.rows()), 1)

    def test_a_later_gh_error_or_oom_kill_does_not_rewrite_a_closed_run(self):
        ev = self.t / "cg" / "claude-bgd@alt.service" / "memory.events"
        ev.parent.mkdir(parents=True)
        ev.write_text("oom_kill 0\n")
        self.start("k1", self.job("k1", state="done", prs=[1]))
        self.start("k2", self.job("k2", state="failed"))
        self.runs("close")
        (self.t / "bin" / "gh").write_text("#!/bin/bash\nexit 1\n")
        ev.write_text("oom_kill 1\n")
        self.runs("close")
        self.assertEqual([r["result"] for r in self.rows()], ["merged", "failed:error"])

    def test_add_writes_an_ended_row_and_bad_lines_survive(self):
        (self.t / "runs.jsonl").write_text("not json\n")
        self.runs("add", "--routine", "proj", "--project", "repo", "--result", "failed:no-account")
        self.runs("close", "--final")
        lines = (self.t / "runs.jsonl").read_text().splitlines()
        self.assertEqual(lines[0], "not json")
        row = json.loads(lines[1])
        self.assertEqual((row["result"], row["end"], row["account"]), ("failed:no-account", row["start"], None))

    def test_table_and_where(self):
        self.result_of("i1", state="done", prs=[1])
        self.result_of("i2", state="done")
        self.start("i3", self.job("i3", state="working", idle=1), routine="other")
        out = self.runs("--since", "7d")
        self.assertRegex(out, r"project\s+result\s+runs\s+tokens_in\s+tokens_out")
        self.assertRegex(out, r"repo\s+merged\s+1\s+200\s+10")
        self.assertRegex(out, r"repo\s+idle\s+1")
        self.assertRegex(out, r"repo\s+running\s+1")
        self.assertRegex(self.runs("--since", "7d", "--by", "account"), r"alt\s+3")
        where = self.runs("where")
        self.assertRegex(where, r"running\s+other")
        self.assertRegex(where, r"last\s+proj\s+.*idle")

    def test_claude_routine_hooks_write_rows_and_never_stop_the_run(self):
        src = (RUNS.parent / "claude-routine").read_text()
        block = src[src.index("# >>> ledger"):src.index("# <<< ledger")]
        script = ("set -euo pipefail\nname=proj repo=repo profile=alt model=opus STUCK_POLL=0\n" + block +
                  '\njob_id() { echo "$FAKE_ID"; }\nledger_start\nledger_add failed:no-account "why not"\necho survived\n')
        env = dict(self.env, PATH=f"{RUNS.parent}:{self.env['PATH']}", FAKE_ID="z1", CLAUDE_CONFIG_DIR=str(self.t))
        p = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        started, failed = self.rows()
        self.assertEqual((started["run"], started["state_file"], started["account"]),
                         ("z1", str(self.t / "jobs" / "z1" / "state.json"), "alt"))
        self.assertEqual((failed["result"], failed["why"]), ("failed:no-account", "why not"))
        # a ledger that cannot be written, and a session the listing does not show: the run carries on
        env.update(RUNS_FILE="/dev/null/x/runs.jsonl", FAKE_ID="")
        p = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("survived", p.stdout)
        self.assertIn("run ledger not written", p.stdout)

    def test_limit_rows_record_reset_at_from_close_add_and_claude_routine(self):
        env = dict(self.env, RUNS_NOW="2026-12-28T15:12:00Z")
        # 1. runs close on a Claude session that ended on a limit records reset_at in UTC.
        sf = self.t / "lim1.json"
        sf.write_text(json.dumps({
            "state": "blocked",
            "detail": "You've hit your 5-hour limit · resets 4pm (UTC)",
            "updatedAt": "2026-12-28T15:12:00Z",
        }))
        subprocess.run([str(RUNS), "start", "--routine", "proj", "--project", "repo", "--account", "alt",
                        "--model", "opus", "--job", "lim1", "--state-file", str(sf)], env=env, check=True)
        subprocess.run([str(RUNS), "close", "--final"], env=env, check=True, capture_output=True)
        r1 = next(r for r in self.rows() if r["run"] == "lim1")
        self.assertEqual(r1["result"], "blocked:limit")
        self.assertEqual(r1.get("reset_at"), "2026-12-28T16:00:00Z")

        # 2. runs close on a build-task state file with reset_at preserves reset_at.
        sf2 = self.t / "builds" / "alpha.json"
        sf2.parent.mkdir(parents=True, exist_ok=True)
        sf2.write_text(json.dumps({
            "run": "lim2", "status": "waiting", "state": "failed", "result": "limit",
            "ended_at": "2026-12-28T15:12:00Z", "reset_at": "2026-12-28T16:00:00Z",
            "detail": "limit reset_at=2026-12-28T16:00:00Z",
        }))
        subprocess.run([str(RUNS), "start", "--routine", "alpha", "--project", "alpha", "--account", "g1",
                        "--model", "m", "--job", "lim2", "--state-file", str(sf2)], env=env, check=True)
        subprocess.run([str(RUNS), "close", "--final"], env=env, check=True, capture_output=True)
        r2 = next(r for r in self.rows() if r["run"] == "lim2")
        self.assertEqual(r2["result"], "limit")
        self.assertEqual(r2.get("reset_at"), "2026-12-28T16:00:00Z")

        # 3. claude-routine ledger_add extracts reset_at for a limit row.
        src = (RUNS.parent / "claude-routine").read_text()
        block = src[src.index("# >>> ledger"):src.index("# <<< ledger")]
        script = ("set -euo pipefail\nname=proj repo=repo profile=alt model=opus\n" + block +
                  '\nledger_add failed:limit "You\'ve hit your 5-hour limit · resets 4pm (UTC)"\n')
        cr_env = dict(env, PATH=f"{RUNS.parent}:{env['PATH']}")
        p = subprocess.run(["bash", "-c", script], env=cr_env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        r3 = [r for r in self.rows() if r["result"] == "failed:limit"][-1]
        self.assertEqual(r3.get("reset_at"), "2026-12-28T16:00:00Z")

    def test_friction_step_kind_and_why_cap(self):
        self.runs("add", "--step", "friction", "--project", "repo-a", "--task", "T-9", "--harness", "agy", "--model", "m",
                  "--kind", "guard", "--why", "x" * 400, "--tokens-in", "0", "--tokens-out", "0")
        self.runs("add", "--step", "friction", "--project", "repo-a", "--kind", "nonsense", "--why", "y")
        a, b = self.rows()
        self.assertEqual((a["step"], a["kind"], len(a["why"])), ("friction", "guard", 300))
        self.assertEqual(b["kind"], "other")
        out = self.runs("score", "--json")
        self.assertNotIn("friction", out)

    def test_add_step_fields_and_validation(self):
        self.runs("add", "--project", "repo-a", "--task", "T-220", "--harness", "claude", "--step", "build", "--model", "claude-sonnet-4-5",
                  "--effort", "high", "--round", "1", "--risk", "normal", "--size", "small", "--verdict", "pass",
                  "--seconds", "42.5", "--pr", "17", "--sha", "abc1234",
                  "--tokens-in", "1000", "--tokens-out", "200", "--tokens-cached", "400")
        (row,) = self.rows()
        self.assertEqual(row["task"], "T-220")
        self.assertEqual(row["harness"], "claude")
        self.assertEqual(row["step"], "build")
        self.assertEqual(row["model"], "claude-sonnet-4-5")
        self.assertEqual(row["effort"], "high")
        self.assertEqual(row["round"], 1)
        self.assertEqual(row["risk"], "normal")
        self.assertEqual(row["size"], "small")
        self.assertEqual(row["verdict"], "pass")
        self.assertEqual(row["seconds"], 42.5)
        self.assertEqual(row["pr"], 17)
        self.assertEqual(row["sha"], "abc1234")
        self.assertEqual(row["tokens_in"], 1000)
        self.assertEqual(row["tokens_out"], 200)
        self.assertEqual(row["tokens_cached"], 400)
        self.assertEqual(row["end"], row["start"])
        self.assertIsNone(row["result"])

        ledger = self.t / "runs.jsonl"
        before = ledger.read_text()
        bad_cases = [
            ("add", "--step", "invalid"),
            ("add", "--step", "build", "--round", "0"),
            ("add", "--step", "build", "--round", "100"),
            ("add", "--step", "build", "--round", "two"),
            ("add", "--step", "build", "--risk", "extreme"),
            ("add", "--step", "build", "--size", "huge"),
            ("add", "--step", "build", "--verdict", "maybe"),
            ("add", "--step", "build", "--seconds", "-1"),
            ("add", "--step", "build", "--seconds", "nan"),
            ("add", "--step", "build", "--task", "not-a-task"),
            ("add", "--step", "build", "--sha", "nothex!"),
            ("add", "--step", "build", "--pr", "0"),
            ("add", "--step", "build", "--tokens-in", "-1"),
            ("add", "--step", "build", "--tokens-out", "abc"),
            ("add", "--step", "build", "--tokens-cached", "-10"),
            ("add", "--routine", "proj"),  # missing --project/--result without --step
        ]
        for args in bad_cases:
            with self.subTest(args=args):
                p = subprocess.run([str(RUNS), *args], env=self.env, capture_output=True, text=True)
                self.assertEqual(p.returncode, 2, f"expected exit 2 for {args}, got {p.returncode}: {p.stderr}")
                self.assertEqual(ledger.read_text(), before)

    def test_old_lines_parse_and_step_lines_leave_old_outputs_byte_identical(self):
        legacy = [
            {"run": "o1", "start": iso(60), "end": iso(50), "routine": "alpha", "project": "repo-a",
             "tasks": ["T-1"], "account": "main", "model": "opus", "tokens_in": 1000, "tokens_out": 50,
             "result": "merged", "prs": ["https://github.com/o/r/pull/1"], "why": None},
            {"run": "o2", "start": iso(30), "end": None, "routine": "beta", "project": "repo-b",
             "tasks": [], "account": "alt", "model": "sonnet", "tokens_in": None, "tokens_out": None,
             "result": None, "prs": [], "why": "working"},
        ]
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in legacy))
        t1 = self.runs("--since", "7d")
        t2 = self.runs("--since", "7d", "--by", "account")
        w1 = self.runs("where")
        self.assertEqual(t1, (
            "project  result   runs  tokens_in  tokens_out\n"
            "repo-a   merged   1     1000       50\n"
            "repo-b   running  1     0          0\n"
        ))

        self.runs("add", "--routine", "alpha", "--project", "repo-a", "--account", "main",
                  "--harness", "claude", "--model", "claude-sonnet-4-5", "--task", "T-10",
                  "--step", "build", "--round", "1", "--verdict", "pass", "--seconds", "30",
                  "--tokens-in", "5000", "--tokens-out", "400")
        self.runs("fault", "--project", "repo-a", "--task", "T-10", "--why", "broken test")

        self.assertEqual(self.runs("--since", "7d"), t1)
        self.assertEqual(self.runs("--since", "7d", "--by", "account"), t2)
        self.assertEqual(self.runs("where"), w1)
        self.runs("close", "--final")
        rows = self.rows()
        step_row = [r for r in rows if r.get("step") == "build"][0]
        fault_row = [r for r in rows if r.get("found_after") == "T-10"][0]
        self.assertIsNone(step_row["result"])
        self.assertIsNotNone(step_row["end"])
        self.assertIsNone(fault_row["result"])
        self.assertIsNotNone(fault_row["end"])

    def test_fault_charges_latest_build_and_review(self):
        p = subprocess.run([str(RUNS), "fault", "--project", "repo-a", "--task", "T-99", "--why", "missing"],
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertTrue(p.stderr.strip() or p.stdout.strip())
        self.assertFalse((self.t / "runs.jsonl").exists())

        self.runs("add", "--project", "repo-a", "--task", "T-10", "--harness", "claude", "--model", "model-a", "--step", "build", "--verdict", "pass")
        self.runs("add", "--project", "repo-a", "--task", "T-10", "--harness", "claude", "--model", "model-b", "--step", "build", "--verdict", "pass")
        self.runs("add", "--project", "repo-a", "--task", "T-10", "--harness", "agy", "--model", "model-r", "--step", "review", "--verdict", "pass")
        # the same task id in another project is another task
        self.runs("add", "--project", "repo-b", "--task", "T-10", "--harness", "agy", "--model", "other", "--step", "build", "--verdict", "pass")
        self.runs("fault", "--project", "repo-a", "--task", "T-10", "--why", "post-merge bug")
        fault = self.rows()[-1]
        self.assertEqual(fault["found_after"], "T-10")
        self.assertEqual(fault["task"], "T-10")
        self.assertEqual(fault["built_by"], "claude/model-b")
        self.assertEqual(fault["reviewed_by"], "agy/model-r")
        self.assertEqual(fault["why"], "post-merge bug")
        self.assertIsNone(fault["result"])

    def test_score_empty_ledger(self):
        out = self.runs("score")
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertEqual(json.loads(self.runs("score", "--json")), [])

    def test_cache_writes_are_billed_above_plain_input(self):
        prices = self.t / "prices.json"
        prices.write_text(json.dumps({"models": {"m": {"in": 4.0, "out": 20.0, "cached": 0.2}}}))
        env = dict(self.env, RUNS_PRICES=str(prices))
        # 100k in = 10k plain + 40k read + 50k written, of which 20k in the 5-minute cache; 1k out; merged on PR 1
        subprocess.run([str(RUNS), "add", "--project", "p", "--task", "T-1", "--harness", "claude", "--step", "review", "--model", "m", "--verdict", "pass",
                        "--pr", "1", "--tokens-in", "100000", "--tokens-out", "1000", "--tokens-cached", "40000",
                        "--tokens-cache-write", "50000", "--tokens-cache-write-5m", "20000"], env=env, check=True, capture_output=True)
        (row,) = self.rows()
        self.assertEqual((row["tokens_cache_write"], row["tokens_cache_write_5m"]), (50000, 20000))
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("runs_mod", str(RUNS))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        want = (10000 * 4 + 40000 * 0.2 + 30000 * 8 + 20000 * 5 + 1000 * 20) / 1e6
        self.assertAlmostEqual(mod.row_cost(row, json.loads(prices.read_text())["models"]), want)

    def test_score_two_harnesses_exact_table_and_prices(self):
        now_ts = datetime.datetime(2026, 12, 20, 12, 0, 0, tzinfo=datetime.timezone.utc)
        prices = self.t / "prices.json"
        prices.write_text(json.dumps({
            "_comment": "test list prices",
            "models": {
                "model-b": {"in": 3.0, "out": 15.0, "cached": 0.3},
                "model-r": {"in": 1.0, "out": 5.0, "cached": 0.1},
            },
        }))
        env = dict(self.env, RUNS_NOW=now_ts.strftime("%Y-%m-%dT%H:%M:%SZ"), RUNS_PRICES=str(prices))
        # Also verify the repo's real lib/prices.json exists and is valid
        repo_prices = json.loads((RUNS.parent.parent.parent / "lib" / "prices.json").read_text())
        self.assertIn("models", repo_prices)
        self.assertTrue(any("list" in str(v).lower() for k, v in repo_prices.items() if k != "models"))

        def ts(days_ago):
            return (now_ts - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

        fixture = [
            # T-1: round 1 build + round 1 gate pass + round 1 review pass + release pass => first-time pass!
            # model-b cost: (50k*3 + 50k*0.3 + 10k*15)/1e6 = (0.15 + 0.015 + 0.15) = 0.3150
            {"run": "s1", "start": ts(2), "end": ts(2), "task": "T-1", "harness": "claude", "model": "model-b",
             "step": "build", "round": 1, "verdict": "pass", "seconds": 100, "pr": 101,
             "tokens_in": 100000, "tokens_out": 10000, "tokens_cached": 50000, "result": None},
            {"run": "s2", "start": ts(2), "end": ts(2), "task": "T-1", "harness": "claude", "model": "model-b",
             "step": "gate", "round": 1, "verdict": "pass", "seconds": 20, "pr": 101, "result": None},
            # model-r cost: (100k*1 + 0 + 10k*5)/1e6 = 0.1500
            {"run": "s3", "start": ts(2), "end": ts(2), "task": "T-1", "harness": "agy", "model": "model-r",
             "step": "review", "round": 1, "verdict": "pass", "seconds": 40, "pr": 101,
             "tokens_in": 100000, "tokens_out": 10000, "tokens_cached": 0, "result": None},
            {"run": "s4", "start": ts(2), "end": ts(2), "task": "T-1", "harness": "claude", "model": "model-b",
             "step": "release", "round": 1, "verdict": "pass", "seconds": 10, "pr": 101, "result": None},
            # T-2: round 1 build + round 1 gate fail + round 2 build + round 1 review pass + release pass => send-back!
            # T-2 model-b build cost: (100k*3 + 0 + 0)/1e6 = 0.3000 + 0.3000 = 0.6000; across 2 merged PRs => (0.315+0.600)/2 = 0.4575
            {"run": "s5", "start": ts(1), "end": ts(1), "task": "T-2", "harness": "claude", "model": "model-b",
             "step": "build", "round": 1, "verdict": "pass", "seconds": 200, "pr": 102,
             "tokens_in": 100000, "tokens_out": 0, "tokens_cached": 0, "result": None},
            {"run": "s6", "start": ts(1), "end": ts(1), "task": "T-2", "harness": "claude", "model": "model-b",
             "step": "gate", "round": 1, "verdict": "fail", "seconds": 30, "pr": 102, "result": None},
            {"run": "s7", "start": ts(1), "end": ts(1), "task": "T-2", "harness": "claude", "model": "model-b",
             "step": "build", "round": 2, "verdict": "pass", "seconds": 150, "pr": 102,
             "tokens_in": 100000, "tokens_out": 0, "tokens_cached": 0, "result": None},
            {"run": "s8", "start": ts(1), "end": ts(1), "task": "T-2", "harness": "agy", "model": "model-r",
             "step": "review", "round": 1, "verdict": "pass", "seconds": 60, "pr": 102,
             "tokens_in": 50000, "tokens_out": 0, "tokens_cached": 0, "result": None},
            {"run": "s9", "start": ts(1), "end": ts(1), "task": "T-2", "harness": "claude", "model": "model-b",
             "step": "release", "round": 1, "verdict": "pass", "seconds": 10, "pr": 102, "result": None},
            # T-3: unknown model => cost per merged PR must be "-", never 0
            {"run": "s10", "start": ts(1), "end": ts(1), "task": "T-3", "harness": "agy", "model": "mystery-m",
             "step": "build", "round": 1, "verdict": "pass", "seconds": 60, "pr": 103,
             "tokens_in": 50000, "tokens_out": 5000, "tokens_cached": 0, "result": None},
            {"run": "s11", "start": ts(1), "end": ts(1), "task": "T-3", "harness": "agy", "model": "mystery-m",
             "step": "release", "round": 1, "verdict": "pass", "seconds": 10, "pr": 103, "result": None},
            # Fault on T-2 charges claude/model-b (build) and agy/model-r (review)
            {"run": "f1", "start": ts(0.5), "end": ts(0.5), "task": "T-2", "found_after": "T-2",
             "built_by": "claude/model-b", "reviewed_by": "agy/model-r", "why": "regression", "result": None},
            # Previous week row (must not appear in --since 7d, must appear in --since 7d --before 7d)
            {"run": "p1", "start": ts(10), "end": ts(10), "task": "T-0", "harness": "claude", "model": "model-b",
             "step": "build", "round": 2, "verdict": "pass", "seconds": 90, "pr": 100, "result": None},
        ]
        (self.t / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in fixture))

        p = subprocess.run([str(RUNS), "score", "--since", "7d"], env=env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        expected = (
            "harness/model   step     runs  first_time_pass  send_backs  faults  median_s  cost_per_pr\n"
            "agy/model-r     review   2     -                0           1       50        $0.1000\n"
            "agy/mystery-m   build    1     0                0           0       60        -\n"
            "agy/mystery-m   release  1     -                0           0       10        -\n"
            "claude/model-b  build    3     1                1           1       150       $0.4575\n"
            "claude/model-b  gate     2     -                0           0       25        -\n"
            "claude/model-b  release  2     -                0           0       10        -\n"
        )
        self.assertEqual(p.stdout, expected)

        pj = subprocess.run([str(RUNS), "score", "--since", "7d", "--before", "7d", "--json"],
                            env=env, capture_output=True, text=True)
        self.assertEqual(pj.returncode, 0, pj.stderr)
        prev = json.loads(pj.stdout)
        self.assertEqual(len(prev), 1)
        self.assertEqual((prev[0]["harness"], prev[0]["model"], prev[0]["step"], prev[0]["send_backs"]),
                         ("claude", "model-b", "build", 1))

    def test_step_and_fault_lines_ignored_by_routine_dispatch(self):
        # Load routine-dispatch module helpers and prove step/fault lines are ignored
        import importlib.machinery
        import importlib.util
        dp = RUNS.parent / "routine-dispatch"
        loader = importlib.machinery.SourceFileLoader("routine_dispatch_mod", str(dp))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        step_row = {"run": "s1", "start": iso(1), "end": iso(1), "routine": "proj", "project": "repo",
                    "account": "alt", "model": "claude-sonnet-4-5", "step": "build", "verdict": "fail",
                    "tasks": [], "result": None}
        fault_row = {"run": "f1", "start": iso(1), "end": iso(1), "routine": None, "project": "repo",
                     "account": None, "model": None, "task": "T-1", "found_after": "T-1",
                     "built_by": "claude/sonnet", "tasks": [], "result": None}
        self.assertEqual(mod.live_runs([step_row, fault_row]), [])
        self.assertEqual(mod.account_blocked("alt", [step_row, fault_row], interactive=False), "")


if __name__ == "__main__":
    unittest.main()
