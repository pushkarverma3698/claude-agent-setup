#!/usr/bin/env python3
"""Tests for T-350: tracker recent and claim overlap warnings.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_recent.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
import unittest

from test_tracker_audit import AuditSandbox, HEADER, ago, readf, render, row, sh, writef


def iso_ago(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def struct_msg(subject, task, actor, fields, run="r1"):
    rec = {"task": task, "actor": actor, "run": run, "fields": fields}
    return f"{subject}\n\n{json.dumps(rec)}"


class TestTrackerRecent(AuditSandbox):
    def setUp(self):
        super().setUp()
        self.tracker_git_b = os.path.join(self.d, "tracker-git-b")
        sh("git", "init", "-q", "-b", "main", self.tracker_git_b)
        sh("git", "config", "user.email", "tracker@example.invalid", cwd=self.tracker_git_b)
        sh("git", "config", "user.name", "tracker", cwd=self.tracker_git_b)
        self.write_conf("linkedin-growth", tracker_repo="acme/tracker-b", code_repo="acme/linkedin", git_url=self.tracker_git_b)

    def seed_proj_a(self):
        t_seed = iso_ago(120)
        r_done_agy = row("T-68", "LinkedIn scheduler", status="Claimed", Agent="manual@mac", Notes="Files: src/linkedin.py")
        r_review_claude = row("T-69", "Retry queue fix", status="Building", Agent="claude/sonnet@vps", Notes="Files: src/retry.py")
        r_wait_agy = row("T-70", "Webhook deploy", status="Building", Agent="agy@mac", Notes="Files: src/webhook.py")
        r_held_claude = row("T-71", "Active parser work", status="Building", Holder="vps:r2:aaa111", Environment="vps", Run="r2", Updated=ago(2), Agent="claude/opus@vps", Notes="Files: src/parser.py")
        r_old_done = row("T-60", "Old shipped task", status="Building", Agent="claude/opus@vps", Notes="Files: src/old.py")
        r_stale_claim = row("T-61", "Stale leftover", status="Claimed", Holder="vps:r0:bbb222", Updated=ago(10), Agent="claude/opus@vps", Notes="Files: src/stale.py")
        r_open = row("T-72", "Queued unrelated", status="Not started", Notes="Files: src/other.py")
        r_sync_agy = row("T-73", "Synced agy card", status="Not started", Agent="manual@mac", Notes="Files: src/linkedin.py")

        rows = [r_done_agy, r_review_claude, r_wait_agy, r_held_claude, r_old_done, r_stale_claim, r_open, r_sync_agy]
        self.commit_tracker(rows, "chore: seed", t_seed)

        # T-60 moved to Done 50h ago (outside 36h, inside 72h)
        r_old_done["Status"] = "Done"
        r_old_done["PR"] = "#60"
        r_old_done["Updated"] = ago(50)
        self.commit_tracker(
            rows,
            struct_msg("tracker: done T-60 (vps:r0:111111)", "T-60", "claude/opus@vps", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": "#60"}}),
            iso_ago(50),
        )

        # T-73 claimed by agy 40h ago (outside 36h), then synced to Done by VPS manual runner 2h ago
        r_sync_agy["Status"] = "Claimed"
        r_sync_agy["Updated"] = ago(40)
        self.commit_tracker(
            rows,
            struct_msg("tracker: claim T-73 (mac:a1:222222)", "T-73", "agy/gemini@mac", {"Status": {"from": "Not started", "to": "Claimed"}}),
            iso_ago(40),
        )

        # T-68 moved to Done by agy 10h ago
        r_done_agy["Status"] = "Done"
        r_done_agy["PR"] = "#101"
        r_done_agy["Updated"] = ago(10)
        self.commit_tracker(
            rows,
            struct_msg("tracker: done T-68 (mac:a1:333333)", "T-68", "agy/unknown@mac", {"Status": {"from": "Claimed", "to": "Done"}, "PR": {"from": "", "to": "#101"}}),
            iso_ago(10),
        )

        # T-69 moved to In review by claude 6h ago
        r_review_claude["Status"] = "In review"
        r_review_claude["PR"] = "#102"
        r_review_claude["Updated"] = ago(6)
        self.commit_tracker(
            rows,
            struct_msg("tracker: beat T-69 (vps:r2:444444)", "T-69", "claude/sonnet@vps", {"Status": {"from": "Building", "to": "In review"}, "PR": {"from": "", "to": "#102"}}),
            iso_ago(6),
        )

        # T-70 moved to Waiting by agy 4h ago
        r_wait_agy["Status"] = "Waiting"
        r_wait_agy["PR"] = "#103"
        r_wait_agy["Updated"] = ago(4)
        self.commit_tracker(
            rows,
            struct_msg("tracker: wait T-70 (mac:a1:555555)", "T-70", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Waiting"}, "PR": {"from": "", "to": "#103"}}),
            iso_ago(4),
        )

        # T-73 synced to Done by VPS manual runner 2h ago -> must still attribute to agy/gemini@mac
        r_sync_agy["Status"] = "Done"
        r_sync_agy["PR"] = "#104"
        r_sync_agy["Updated"] = ago(2)
        self.commit_tracker(
            rows,
            struct_msg("tracker: sync (vps:cron:666666)", "T-73", "manual/unknown@vps", {"Status": {"from": "Claimed", "to": "Done"}, "PR": {"from": "", "to": "#104"}}),
            iso_ago(2),
        )

        # T-71 updated 1h ago (held now)
        r_held_claude["Updated"] = ago(1)
        self.commit_tracker(
            rows,
            struct_msg("tracker: beat T-71 (vps:r2:aaa111)", "T-71", "claude/opus@vps", {"Updated": {"from": ago(2), "to": ago(1)}}),
            iso_ago(1),
        )
        return rows

    def test_recent_cache_writes_json_for_the_session_hooks(self):
        """T-352: --cache writes every entry as JSON, atomically, and prints nothing."""
        self.seed_proj_a()
        cache = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"t352-brief-cache-{os.getpid()}.json")
        r = self.run_tracker("recent", "--since", "36h", "--project", "proj-a", "--cache", cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")
        with open(cache) as fh:
            d = json.load(fh)
        self.assertEqual([e["task"] for e in d["entries"]], ["T-71", "T-73", "T-70", "T-69", "T-68"])
        self.assertEqual(d["entries"][0]["project"], "proj-a")
        self.assertIn("written", d)
        os.remove(cache)

    def test_recent_project_filters_status_window_order_and_real_agent(self):
        self.seed_proj_a()
        r = self.run_tracker("recent", "--since", "36h", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5, r.stdout)

        # Newest first: T-71 (1h), T-73 (2h), T-70 (4h), T-69 (6h), T-68 (10h)
        ids = [ln.split("|")[1].strip() for ln in lines]
        self.assertEqual(ids, ["T-71", "T-73", "T-70", "T-69", "T-68"], r.stdout)

        # Check id, title, PR and real agent
        self.assertIn("Active parser work", lines[0])
        self.assertIn("claude/opus@vps", lines[0])
        self.assertIn("held", lines[0].lower())

        self.assertIn("Synced agy card", lines[1])
        self.assertIn("#104", lines[1])
        self.assertIn("agy/gemini@mac", lines[1])
        self.assertNotIn("manual/unknown@vps", lines[1])

        self.assertIn("#103", lines[2])
        self.assertIn("Waiting", lines[2])
        self.assertIn("agy/gemini@mac", lines[2])

        self.assertIn("#102", lines[3])
        self.assertIn("In review", lines[3])
        self.assertIn("claude/sonnet@vps", lines[3])

        self.assertIn("#101", lines[4])
        self.assertIn("Done", lines[4])
        self.assertIn("agy/unknown@mac", lines[4])

        # Excluded rows
        self.assertNotIn("T-60", r.stdout)
        self.assertNotIn("T-61", r.stdout)
        self.assertNotIn("T-72", r.stdout)

    def test_recent_without_project_covers_every_project_and_72h_linkedin(self):
        self.seed_proj_a()
        li_rows = [row("T-86", "LinkedIn carousels", status="Building", Agent="manual@mac")]
        self.commit_tracker(li_rows, "chore: seed", iso_ago(90), git_dir=self.tracker_git_b)
        li_rows[0]["Status"] = "Done"
        li_rows[0]["PR"] = "#186"
        li_rows[0]["Updated"] = ago(48)
        self.commit_tracker(
            li_rows,
            struct_msg("tracker: done T-86 (mac:a1:999999)", "T-86", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": "#186"}}),
            iso_ago(48),
            git_dir=self.tracker_git_b,
        )

        # Without --project covers both proj-a and linkedin-growth
        r = self.run_tracker("recent", "--since", "72h")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("proj-a", r.stdout)
        self.assertIn("T-60", r.stdout)  # 50h ago is inside 72h
        self.assertIn("linkedin-growth", r.stdout)
        self.assertIn("T-86", r.stdout)
        self.assertIn("#186", r.stdout)
        self.assertIn("agy/gemini@mac", r.stdout)

        # With --project linkedin-growth shows only linkedin-growth
        r2 = self.run_tracker("recent", "--since", "72h", "--project", "linkedin-growth")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("T-86", r2.stdout)
        self.assertIn("agy", r2.stdout)
        self.assertNotIn("T-68", r2.stdout)

    def test_recent_caps_at_25_and_names_omitted_count(self):
        rows = [row(f"T-{i}", f"Card {i}", status="Building") for i in range(1, 31)]
        self.commit_tracker(rows, "chore: seed", iso_ago(80))
        for i, rec in enumerate(rows, start=1):
            rec["Status"] = "Done"
            rec["PR"] = f"#{200 + i}"
            hrs = 31 - i  # T-30 is 1h ago, T-1 is 30h ago
            rec["Updated"] = ago(hrs)
            self.commit_tracker(
                rows,
                struct_msg(f"tracker: done T-{i} (mac:a1:abcdef)", f"T-{i}", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": f"#{200 + i}"}}),
                iso_ago(hrs),
            )

        r = self.run_tracker("recent", "--since", "36h", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 25, r.stdout)
        card_lines = [ln for ln in lines if " | T-" in ln]
        self.assertEqual(len(card_lines), 24, r.stdout)
        self.assertEqual(card_lines[0].split("|")[1].strip(), "T-30")
        self.assertEqual(card_lines[-1].split("|")[1].strip(), "T-7")
        self.assertIn("6", lines[-1])
        self.assertIn("left out", lines[-1].lower())

    def test_recent_caps_at_25_lines_globally_across_projects(self):
        rows_a = [row(f"T-{i}", f"A card {i}", status="Building", Agent="claude/opus@vps") for i in range(1, 21)]
        rows_b = [row(f"T-{i}", f"B card {i}", status="Building", Agent="agy/gemini@mac") for i in range(1, 21)]
        self.commit_tracker(rows_a, "chore: seed", iso_ago(80))
        self.commit_tracker(rows_b, "chore: seed", iso_ago(80), git_dir=self.tracker_git_b)
        for i, rec in enumerate(rows_a, start=1):
            rec["Status"] = "Done"
            rec["PR"] = f"#{100 + i}"
            hrs = 21 - i
            rec["Updated"] = ago(hrs)
            self.commit_tracker(
                rows_a,
                struct_msg(f"tracker: done T-{i} (vps:r1:aaaaaa)", f"T-{i}", "claude/opus@vps", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": f"#{100 + i}"}}),
                iso_ago(hrs),
            )
        for i, rec in enumerate(rows_b, start=1):
            rec["Status"] = "Done"
            rec["PR"] = f"#{200 + i}"
            hrs = 21 - i
            rec["Updated"] = ago(hrs)
            self.commit_tracker(
                rows_b,
                struct_msg(f"tracker: done T-{i} (mac:a1:bbbbbb)", f"T-{i}", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": f"#{200 + i}"}}),
                iso_ago(hrs),
                git_dir=self.tracker_git_b,
            )

        r = self.run_tracker("recent", "--since", "36h")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 25, r.stdout)
        card_lines = [ln for ln in lines if " | T-" in ln]
        self.assertEqual(len(card_lines), 24, r.stdout)
        self.assertIn("16", lines[-1])
        self.assertIn("left out", lines[-1].lower())

    def test_recent_credits_builder_not_closer_for_next_done_and_audit(self):
        r_next = row("T-80", "Closed by next", status="In review", Agent="agy/gemini@mac")
        r_done = row("T-81", "Closed by reviewer done", status="In review", Agent="codex/gpt@mac")
        r_audit = row("T-82", "Closed by audit repair", status="Building", Agent="agy/gemini@mac")
        r_enrich = row("T-83", "Model enriched from claim", status="Not started", Agent="agy@mac")
        rows = [r_next, r_done, r_audit, r_enrich]
        self.commit_tracker(rows, "chore: seed", iso_ago(30))

        # T-83 claimed by agy/gemini@mac (Agent column only has agy@mac)
        r_enrich["Status"] = "Claimed"
        r_enrich["Updated"] = ago(20)
        self.commit_tracker(
            rows,
            struct_msg("tracker: claim T-83 (mac:a1:000000)", "T-83", "agy/gemini@mac", {"Status": {"from": "Not started", "to": "Claimed"}}),
            iso_ago(20),
        )
        # T-80 flipped to Done by VPS Claude running `tracker next`
        r_next["Status"] = "Done"
        r_next["PR"] = "#180"
        r_next["Updated"] = ago(4)
        self.commit_tracker(
            rows,
            struct_msg("tracker: next (vps:r1:111111)", "T-80", "claude/opus@vps", {"Status": {"from": "In review", "to": "Done"}, "PR": {"from": "", "to": "#180"}}),
            iso_ago(4),
        )
        # T-81 flipped to Done by Claude reviewer running `tracker done`
        r_done["Status"] = "Done"
        r_done["PR"] = "#181"
        r_done["Updated"] = ago(3)
        self.commit_tracker(
            rows,
            struct_msg("tracker: done T-81 (vps:r2:222222)", "T-81", "claude/opus@vps", {"Status": {"from": "In review", "to": "Done"}, "PR": {"from": "", "to": "#181"}}),
            iso_ago(3),
        )
        # T-82 flipped to Done by VPS Claude running `tracker audit --repair`
        r_audit["Status"] = "Done"
        r_audit["PR"] = "#182"
        r_audit["Updated"] = ago(2)
        self.commit_tracker(
            rows,
            struct_msg("tracker: audit repair (vps:r3:333333)", "T-82", "claude/opus@vps", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": "#182"}}),
            iso_ago(2),
        )
        # T-83 flipped to Done by Claude running `tracker next`
        r_enrich["Status"] = "Done"
        r_enrich["PR"] = "#183"
        r_enrich["Updated"] = ago(1)
        self.commit_tracker(
            rows,
            struct_msg("tracker: next (vps:r4:444444)", "T-83", "claude/opus@vps", {"Status": {"from": "Claimed", "to": "Done"}, "PR": {"from": "", "to": "#183"}}),
            iso_ago(1),
        )

        r = self.run_tracker("recent", "--since", "36h", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        by_id = {ln.split("|")[1].strip(): ln for ln in r.stdout.splitlines() if " | T-" in ln}
        self.assertIn("agy/gemini@mac", by_id["T-80"])
        self.assertNotIn("claude/opus@vps", by_id["T-80"])
        self.assertIn("codex/gpt@mac", by_id["T-81"])
        self.assertNotIn("claude/opus@vps", by_id["T-81"])
        self.assertIn("agy/gemini@mac", by_id["T-82"])
        self.assertNotIn("claude/opus@vps", by_id["T-82"])
        self.assertIn("agy/gemini@mac", by_id["T-83"])
        self.assertNotIn("claude/opus@vps", by_id["T-83"])

    def test_recent_passes_since_bound_to_git_log(self):
        import importlib.machinery
        import importlib.util
        tracker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "tracker")
        loader = importlib.machinery.SourceFileLoader("tracker_mod_since", tracker_path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        self.seed_proj_a()
        calls = []
        orig_run = subprocess.run

        def spy_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and "log" in cmd:
                calls.append(cmd)
            return orig_run(cmd, *args, **kwargs)

        old_env = os.environ.copy()
        try:
            os.environ.update(self.env)
            cfg = mod.load_conf(type("A", (), {"conf": None, "project": "proj-a"})())
            mod.subprocess.run = spy_run
            cutoff = mod.parse_since("36h")
            mod.recent_entries(cfg, cutoff)
        finally:
            mod.subprocess.run = orig_run
            os.environ.clear()
            os.environ.update(old_env)

        self.assertTrue(calls, "expected git log to be called")
        self.assertTrue(any(str(arg).startswith("--since=") for arg in calls[0]), calls[0])

    def test_recent_handles_legacy_commit_and_agent_column(self):
        rows = [row("T-40", "Legacy card", status="Building", Agent="agy/gemini@mac")]
        self.commit_tracker(rows, "chore: seed", iso_ago(20))
        rows[0]["Status"] = "Done"
        rows[0]["PR"] = "#40"
        rows[0]["Updated"] = ago(2)
        self.commit_tracker(rows, "manual csv update", iso_ago(2), author="someone")

        r = self.run_tracker("recent", "--since", "36h", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-40", r.stdout)
        self.assertIn("#40", r.stdout)
        self.assertIn("agy/gemini@mac", r.stdout)

    def test_recent_rejects_bad_since(self):
        r = self.run_tracker("recent", "--since", "yesterday", "--project", "proj-a")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--since", r.stderr)

    def test_recent_in_help(self):
        r = self.run_tracker("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("recent", r.stdout)


class TestClaimOverlaps(AuditSandbox):
    def _seed_overlap_history(self, count_shipped=2):
        rows = []
        for i in range(1, count_shipped + 1):
            rows.append(row(f"T-{100 + i}", f"Shipped shared {i}", status="Building", Agent="agy/gemini@mac", Notes="Files: src/shared.py"))
        rows.append(row("T-190", "Shipped unrelated", status="Building", Agent="agy/gemini@mac", Notes="Files: src/unrelated.py"))
        rows.append(row("T-195", "Old shipped shared", status="Building", Agent="agy/gemini@mac", Notes="Files: src/shared.py"))
        rows.append(row("T-196", "Held shared", status="Building", Holder="mac:a1:123456", Environment="mac", Run="a1", Updated=ago(1), Agent="agy/gemini@mac", Notes="Files: src/shared.py"))
        rows.append(row("T-197", "Held unrelated", status="Building", Holder="mac:a1:654321", Environment="mac", Run="a1", Updated=ago(1), Agent="claude/opus@vps", Notes="Files: src/other.py"))
        rows.append(row("T-200", "Claim me", status="Not started", Notes="Files: src/shared.py"))
        self.commit_tracker(rows, "chore: seed", iso_ago(120))

        # Old shipped (>72h ago)
        for rec in rows:
            if rec["Task ID"] == "T-195":
                rec["Status"] = "Done"
                rec["PR"] = "#95"
                rec["Updated"] = ago(80)
                self.commit_tracker(
                    rows,
                    struct_msg("tracker: done T-195 (mac:a1:000000)", "T-195", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": "#95"}}),
                    iso_ago(80),
                )

        # Shipped unrelated (within 72h)
        for rec in rows:
            if rec["Task ID"] == "T-190":
                rec["Status"] = "Done"
                rec["PR"] = "#90"
                rec["Updated"] = ago(5)
                self.commit_tracker(
                    rows,
                    struct_msg("tracker: done T-190 (mac:a1:111111)", "T-190", "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": "#90"}}),
                    iso_ago(5),
                )

        # Shipped shared (within 72h)
        for i in range(1, count_shipped + 1):
            tid = f"T-{100 + i}"
            hrs = count_shipped + 2 - i
            for rec in rows:
                if rec["Task ID"] == tid:
                    rec["Status"] = "Done"
                    rec["PR"] = f"#{300 + i}"
                    rec["Updated"] = ago(hrs)
                    self.commit_tracker(
                        rows,
                        struct_msg(f"tracker: done {tid} (mac:a1:222222)", tid, "agy/gemini@mac", {"Status": {"from": "Building", "to": "Done"}, "PR": {"from": "", "to": f"#{300 + i}"}}),
                        iso_ago(hrs),
                    )
        self.put_csv(rows)
        return rows

    def test_claim_prints_overlaps_on_stderr_and_keeps_stdout_parseable(self):
        self._seed_overlap_history(count_shipped=2)
        r = self.run_tracker("claim", "T-200", "--project", "proj-a", env={"AGY_SESSION_ID": "s1", "TRACKER_AGENT": ""})
        self.assertEqual(r.returncode, 0, r.stderr)
        first = r.stdout.splitlines()[0]
        self.assertTrue(first.startswith("CLAIMED T-200 branch "), first)
        self.assertNotIn("T-101", r.stdout)
        self.assertNotIn("T-196", r.stdout)

        # stderr lists overlapping shipped (in 72h) and held cards, not unrelated or >72h
        self.assertIn("T-196", r.stderr)
        self.assertIn("T-101", r.stderr)
        self.assertIn("T-102", r.stderr)
        self.assertIn("src/shared.py", r.stderr)
        self.assertIn("agy/gemini@mac", r.stderr)
        self.assertNotIn("T-190", r.stderr)
        self.assertNotIn("T-195", r.stderr)
        self.assertNotIn("T-197", r.stderr)

        # agent_name also records agy when AGY_SESSION_ID is set
        row_after = self.read_rows()["T-200"]
        self.assertIn("agy", row_after["Agent"])

    def test_claim_caps_overlaps_at_5(self):
        self._seed_overlap_history(count_shipped=7)
        r = self.run_tracker("claim", "T-200", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.splitlines()[0].startswith("CLAIMED T-200 branch "), r.stdout)
        overlap_lines = [ln for ln in r.stderr.splitlines() if "shared:" in ln]
        self.assertEqual(len(overlap_lines), 5, r.stderr)

    def test_claim_succeeds_when_git_history_lookup_fails(self):
        rows = self._seed_overlap_history(count_shipped=1)
        self.put_csv(rows)
        bad_url = os.path.join(self.d, "does-not-exist-repo")
        r = self.run_tracker("claim", "T-200", "--project", "proj-a", env={"TRACKER_GIT_URL": bad_url})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.splitlines()[0].startswith("CLAIMED T-200 branch "), r.stdout)
        # Held overlap from fetched table is still reported even though git history failed
        self.assertIn("T-196", r.stderr)

    def test_claim_succeeds_when_held_lookup_fails(self):
        self._seed_overlap_history(count_shipped=1)
        # Verify by importing tracker and breaking table.state for the held lookup
        import importlib.machinery
        import importlib.util
        import io as _io
        from contextlib import redirect_stderr
        tracker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "tracker")
        loader = importlib.machinery.SourceFileLoader("tracker_mod", tracker_path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        old_env = os.environ.copy()
        try:
            os.environ.update(self.env)
            cfg = mod.load_conf(type("A", (), {"conf": None, "project": "proj-a"})())
            _, tbl = mod.fetch(cfg)

            def boom(_rec):
                raise RuntimeError("held boom")

            tbl.state = boom
            buf = _io.StringIO()
            with redirect_stderr(buf):
                mod.print_claim_overlaps(cfg, tbl, "T-200")
            err = buf.getvalue()
            # Shipped overlap from git history is still printed despite held lookup throwing
            self.assertIn("T-101", err)
            self.assertIn("held boom", err)
        finally:
            os.environ.clear()
            os.environ.update(old_env)


if __name__ == "__main__":
    unittest.main()
