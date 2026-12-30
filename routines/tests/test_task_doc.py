#!/usr/bin/env python3
"""Tests for routines/bin/task-doc (local temp git repos, no network).
Usage: python3 routines/tests/test_task_doc.py"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "bin" / "task-doc"


def git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def make_doc(base, **overrides):
    fm = {
        "task": "T-212",
        "project": "acme-api",
        "repo": "acme/acme-api",
        "base": base,
        "risk": "normal",
        "size": "small",
        "by": "planner",
    }
    fm.update(overrides.pop("fm", {}))
    for k in overrides.pop("drop_fm", ()):
        fm.pop(k, None)

    sections = {
        "Problem": "On 2026-12-20, 0 of 12 retries preserved the idempotency key.",
        "Files": "- `src/app.py:process_item`\n- `src/new_guard.py` (new)",
        "Done when": "1. Real path: POST /retry returns 200 and preserves the key on 3 consecutive calls.\n2. Duplicate key is refused with 409.",
        "Tests": "- Failing first: `test_retry_keeps_key` fails before the fix.\n- Gate: `python3 -m unittest tests/test_app.py`",
        "Must refuse": "- Missing or blank idempotency key returns 400.",
        "Must not change": "- Existing `/health` response format stays identical.",
        "Decisions": "- Keep key storage in memory for this slice (reversible).",
        "Out of scope": "- Cross-region replication of keys.",
        "Output format": "- One PR with the fix and its test.",
        "Tools and sources": "- `src/app.py` and the repo rules.",
        "Evidence": "- Log of 2026-12-20: 12 retries, 0 keys kept.",
    }
    sections.update(overrides.pop("sections", {}))
    for k in overrides.pop("drop_sections", ()):
        sections.pop(k, None)

    parts = []
    if not overrides.pop("no_fm", False):
        lines = ["---"] + [f"{k}: {v}" for k, v in fm.items()] + ["---"]
        parts.append("\n".join(lines))
    parts.append("# T-212: Preserve retry key")
    for heading, body in sections.items():
        parts.append(f"## {heading}\n{body}")
    return "\n\n".join(parts) + "\n"


class TaskDocTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        self.repo = self.t / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text(
            "def process_item(key):\n    return key\n\ndef handle_all():\n    return True\n"
        )
        (self.repo / "src" / "existing.py").write_text("VALUE = 1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "initial")
        self.base = git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def write_doc(self, text, name="task.md"):
        p = self.t / name
        p.write_text(text, encoding="utf-8")
        return p

    def run_tool(self, *args):
        return subprocess.run(
            ["python3", str(TOOL), *args],
            capture_output=True,
            text=True,
        )

    def test_new_prints_skeleton_that_fails_check(self):
        r = self.run_tool("new", "T-99", "--project", "acme", "--repo", str(self.repo), "--title", "Fix retries")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"base: {self.base}", r.stdout)
        self.assertIn("task: T-99", r.stdout)
        self.assertIn("project: acme", r.stdout)
        self.assertIn("Fix retries", r.stdout)
        p = self.write_doc(r.stdout, "skel.md")
        c = self.run_tool("check", str(p), "--repo", str(self.repo))
        self.assertEqual(c.returncode, 1, c.stdout + c.stderr)
        self.assertTrue(len(c.stdout.strip().splitlines()) >= 1)

    def card(self, text, *extra, risk="", title="Keep the key", gate="GATE='bash run.sh'  # c\n"):
        repo = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp))
        git(repo, "init", "-q"); (repo / "src").mkdir(); (repo / "src" / "app.py").write_text("x\n"); (repo / "src" / "b.py").write_text("x\n")
        git(repo, "add", "."); git(repo, "commit", "-qm", "i")
        data = {"task": "T-9", "title": title, "columns": [["Risk", risk], ["Acceptance criteria", text]]}
        (repo / "card.json").write_text(json.dumps(data)); (repo / "p1.conf").write_text(gate)
        tr = repo / "tracker"; tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n"); tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo)}
        r = subprocess.run(["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo), *extra], capture_output=True, text=True, env=env)
        if r.returncode:
            return r, None
        (repo / "brief.md").write_text(r.stdout)
        sh = subprocess.run(["python3", str(TOOL), "show", str(repo / "brief.md"), "--json"], capture_output=True, text=True, check=True)
        return r, json.loads(sh.stdout)

    BRIEF = ("Objective", "Output format", "Tools and sources", "Boundaries", "Evidence", "Done when")
    FULL = ("Problem: retries lose the key. Objective: keep the key. Output format: one PR. Tools and sources: src/app.py. "
            "Boundaries: leave the health check as it is. Evidence: log of 2026-12-20. Files: src/app.py. Done when: (1) it keeps the key")

    def check_card(self, brief):
        p = self.write_doc(brief, "brief.md")
        return self.run_tool("check", str(p), "--repo", str(self.repo), "--card")

    def test_card_reads_a_snapshot_instead_of_running_tracker_show(self):
        """T-395: the tracker already holds the table, so `next` hands task-doc the cards and no `tracker show` runs."""
        repo = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp))
        git(repo, "init", "-q"); (repo / "src").mkdir(); (repo / "src" / "app.py").write_text("x\n")
        git(repo, "add", "."); git(repo, "commit", "-qm", "i")
        (repo / "p1.conf").write_text("GATE='bash run.sh'\n")
        tr = repo / "tracker"; tr.write_text("#!/bin/sh\necho tracker show must not run >&2\nexit 3\n"); tr.chmod(0o755)
        snap = repo / "cards.json"
        snap.write_text(json.dumps({"T-9": {"task": "T-9", "title": "t", "status": "Not started",
                                            "columns": [["Acceptance criteria", "Problem: x. Files: src/app.py. Done when: (1) it works"]]}}))
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo), "TASK_DOC_CARDS": str(snap)}
        r = subprocess.run(["python3", str(TOOL), "card", "T-9", "--lead", "--project", "p1", "--repo", str(repo)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("does not state Objective", r.stderr)

    def test_a_card_brief_carries_every_section_and_check_refuses_one_without(self):
        r, doc = self.card("Problem: x. Files: src/app.py. Done when: (1) it works")
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in self.BRIEF:
            self.assertTrue(doc["sections"].get(name), name)
        brief = r.stdout.replace(doc["front_matter"]["base"], self.base[:12])
        self.assertEqual(self.check_card(brief).returncode, 0, self.check_card(brief).stdout)
        for name in self.BRIEF:
            c = self.check_card(re.sub(rf"(?ms)^## {name}\n.*?(?=^## )", "", brief))
            self.assertEqual(c.returncode, 1, name)
            self.assertIn(f"{name}: missing section", c.stdout)

    def test_the_leads_card_must_state_the_whole_brief(self):
        r, doc = self.card(self.FULL, "--lead")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("leave the health check as it is", doc["sections"]["Boundaries"])
        self.assertIn("keep the key", doc["sections"]["Objective"])
        for label, name in (("Objective:", "Objective"), ("Output format:", "Output format"), ("Tools and sources:", "Tools and sources"),
                            ("Boundaries:", "Boundaries"), ("Evidence:", "Evidence"), ("Done when:", "Done when")):
            r, _ = self.card(self.FULL.replace(label, "Note:"), "--lead")
            self.assertEqual(r.returncode, 1, label)
            self.assertIn(name, r.stderr)

    def bundle(self, lead, members, *extra):
        repo = Path(tempfile.mkdtemp(dir=self.tmp.name))
        git(repo, "init", "-q"); (repo / "src").mkdir(); (repo / "src" / "app.py").write_text("x\n"); (repo / "src" / "b.py").write_text("x\n")
        git(repo, "add", "."); git(repo, "commit", "-qm", "i")
        rows = {"T-9": (lead, "Not started", ""), **members}
        for tid, (text, status, risk) in rows.items():
            (repo / f"{tid}.json").write_text(json.dumps({"task": tid, "title": f"title {tid}", "status": status, "columns": [["Risk", risk], ["Acceptance criteria", text]]}))
        (repo / "p1.conf").write_text("GATE='bash run.sh'\n")
        tr = repo / "tracker"; tr.write_text(f'#!/bin/sh\ncat {repo}/"$2".json\n'); tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo)}
        return subprocess.run(["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo), *extra], capture_output=True, text=True, env=env)

    def test_a_bundled_lead_card_is_one_brief_with_every_members_work(self):
        r = self.bundle("Files: src/app.py. Done when: (1) app keeps it\nBundle: T-10 T-11",
                        {"T-10": ("Files: src/b.py. Out of scope: the docs. Done when: (1) b keeps it", "Not started", "risky"),
                         "T-11": ("Files: src/b.py. Done when: (1) already shipped", "Done", "")})
        self.assertEqual(r.returncode, 0, r.stderr)
        for want in ("bundle: T-10\n", "1. app keeps it", "2. T-10: b keeps it", "- `src/app.py`", "- `src/b.py`", "risk: risky", "the docs"):
            self.assertIn(want, r.stdout)
        self.assertNotIn("already shipped", r.stdout)

    def test_a_bundle_member_that_cannot_be_built_stops_the_bundle(self):
        r = self.bundle("Files: src/app.py. Done when: (1) a\nBundle: T-10", {"T-10": ("Files: src/b.py.", "Not started", "")})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("T-10", r.stderr)

    def test_a_repo_line_picks_the_repo_and_only_a_gate_line_is_a_gate(self):
        clones = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp)); other = clones / "scripts"
        other.mkdir(); git(other, "init", "-q", "-b", "main"); (other / "bh-ci").write_text("x\n"); git(other, "add", "."); git(other, "commit", "-qm", "i")
        git(other, "update-ref", "refs/remotes/origin/dev", "HEAD")
        loop = "Test loop: failing test first; gate: bash run-changed.sh; the PR shows the test red on main."
        for extra, want in (("", "bash run.sh"), ("\nGate: `python3 other.py`.", "python3 other.py")):
            repo = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp))
            git(repo, "init", "-q"); (repo / "a.py").write_text("x\n"); git(repo, "add", "."); git(repo, "commit", "-qm", "i")
            text = f"Problem: x.\nRepo: acme/scripts{extra}\nFiles: bh-ci\nDone when: (1) it works\n{loop}"
            (repo / "card.json").write_text(json.dumps({"task": "T-9", "title": "t", "columns": [["Acceptance criteria", text]]})); (repo / "p1.conf").write_text("GATE='bash run.sh'\nGUARD_REPOS=('acme/scripts|bases=dev main|x=1')\n")
            tr = repo / "tracker"; tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n"); tr.chmod(0o755)
            env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo), "TASK_DOC_CLONES": str(clones)}
            r = subprocess.run(["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo)], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("repo: acme/scripts", r.stdout); self.assertIn("base_branch: dev", r.stdout)
            self.assertNotIn("a.py", r.stdout.split("## Files")[1].split("##")[0]); self.assertIn("- `bh-ci`", r.stdout)
            self.assertIn(f"- Gate: `{want}`", r.stdout)
            self.assertIn("gate: bash run-changed.sh; the PR shows the test red on main.", r.stdout)

    def overlay_card(self, text, guard):
        clones = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp)); other = clones / "scripts"
        other.mkdir(); git(other, "init", "-q", "-b", "main"); (other / "bh-ci").write_text("x\n"); git(other, "add", "."); git(other, "commit", "-qm", "i")
        repo = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp))
        git(repo, "init", "-q"); (repo / "bin").mkdir(); (repo / "bin" / "heavy-slot").write_text("x\n"); git(repo, "add", "."); git(repo, "commit", "-qm", "i")
        (repo / "card.json").write_text(json.dumps({"task": "T-9", "title": "t", "columns": [["Acceptance criteria", text]]})); (repo / "p1.conf").write_text("GATE='bash run.sh'\n" + guard)
        tr = repo / "tracker"; tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n"); tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo), "TASK_DOC_CLONES": str(clones)}
        return subprocess.run(["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo)], capture_output=True, text=True, env=env)

    def test_a_word_in_an_overlay_cards_files_is_not_a_second_repo_but_a_path_is(self):
        guard = "GUARD_REPOS=('acme/scripts|bases=main|x=1')\n"
        r = self.overlay_card("Repo: acme/scripts\nFiles: bh-ci, in node:24 with heavy-slot, as bh-ci does\nDone when: (1) ok", guard)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.overlay_card("Repo: acme/scripts\nFiles: bh-ci, bin/heavy-slot\nDone when: (1) ok", guard)
        self.assertEqual(r.returncode, 1); self.assertIn("card spans two repos: split it", r.stderr)

    def test_a_card_naming_an_absolute_path_is_refused(self):
        r, _ = self.card("Files: src/app.py, /etc/claude-routines/<name>.conf\nDone when: (1) ok")
        self.assertEqual(r.returncode, 1); self.assertIn("card names files outside", r.stderr); self.assertIn("/etc/claude-routines/", r.stderr)

    def test_a_card_naming_a_folder_the_repo_lacks_is_refused(self):
        r, _ = self.card("Files: src/app.py, ai-tools/agent-overlay/skills/x/SKILL.md\nDone when: (1) ok")
        self.assertEqual(r.returncode, 1); self.assertIn("card names files outside", r.stderr); self.assertIn("ai-tools/agent-overlay/skills/x/SKILL.md", r.stderr)

    def test_a_new_file_under_an_existing_folder_and_prose_slashes_pass(self):
        r, _ = self.card("Files: src/app.py, src/new_mod.py (new), read/write and/or https://example.com/a/b.md\nDone when: (1) ok")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_repo_that_the_lane_does_not_guard_is_refused(self):
        r = self.overlay_card("Repo: acme/scripts\nFiles: bh-ci\nDone when: (1) ok", "GUARD_REPOS=('acme/other|bases=main|x=1')\n")
        self.assertEqual(r.returncode, 1); self.assertIn("not in the lane's GUARD_REPOS", r.stderr)

    def test_t268_repo_note_formats_short_name_and_extensionless_overlay_files(self):
        """T-268: dated `Repo YYYY-MM-DD:`, flattened `Note YYYY-MM-DD: Repo:`, bold/inline `Repo:`, short repo names
        (`Repo: scripts`), later-note override, and extensionless overlay paths must never silently target the project repo."""
        guard = "GUARD_REPOS=('acme/scripts|bases=main|x=1')\n"
        for label, card_text in (
            ("dated_repo_note", "Problem: x.\nFiles: bh-ci\nDone when: (1) ok\nRepo 2026-12-30: acme/scripts"),
            ("note_with_repo", "Problem: x.\nFiles: bh-ci\nDone when: (1) ok\nNote 2026-12-30: Repo: acme/scripts"),
            ("inline_sentence_repo", "Objective 2026-12-30: fix X. Repo: acme/scripts. Files: bh-ci. Done when: (1) ok"),
            ("bold_repo", "**Repo:** `acme/scripts`\nFiles: bh-ci\nDone when: (1) ok"),
            ("later_dated_repo_wins", "Repo: acme/other\nFiles: bh-ci\nDone when: (1) ok\nRepo 2026-12-30: acme/scripts"),
            ("short_repo_name", "Repo: scripts\nFiles: bh-ci\nDone when: (1) ok"),
            ("dated_short_repo_name", "Files: bh-ci\nDone when: (1) ok\nRepo 2026-12-30: scripts"),
            ("files_before_repo", "Files: bh-ci\nRepo: acme/scripts\nDone when: (1) ok"),
        ):
            with self.subTest(case=label):
                r = self.overlay_card(card_text, guard)
                self.assertEqual(r.returncode, 0, f"{label}: {r.stderr}")
                self.assertIn("repo: acme/scripts\n", r.stdout, label)
                self.assertIn("- `bh-ci`", r.stdout.split("## Files")[1].split("##")[0], label)

        # Dated Gate note overrides earlier Gate line (and still ignores inline `; gate:` in Test loop).
        r = self.overlay_card(
            "Repo 2026-12-30: acme/scripts\nGate: `echo old`\nGate 2026-12-30: `python3 new.py`\nFiles: bh-ci\nDone when: (1) ok\n",
            guard,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("- Gate: `python3 new.py`", r.stdout)

        # Unknown short repo name must be refused, never silently routed to the project's own repo.
        r = self.overlay_card("Repo: mystery\nFiles: bin/heavy-slot\nDone when: (1) ok", guard)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not in the lane's GUARD_REPOS", r.stderr)

        # Extensionless overlay paths and trailing-slash overlay dirs without `Repo:` must be refused, not silently accepted.
        _, r = self.install_env(
            ["routines/bin/build-task"],
            ["ai-tools/agent-overlay/sync-agent-rules"],
            "Files: ai-tools/agent-overlay/sync-agent-rules\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card names files outside", r.stderr)
        self.assertIn("ai-tools/agent-overlay/sync-agent-rules", r.stderr)

        r, _ = self.card("Files: src/app.py, ai-tools/agent-overlay/claude-routines/\nDone when: (1) ok")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card names files outside", r.stderr)

    def install_env(self, build_files, overlay_files, text, extra_overlays=(), guard=None, *extra_args):
        """Set up a build repo and an overlay repo in temp dirs (no network) and run `task-doc card`."""
        clones = Path(tempfile.mkdtemp(dir=self.tmp.name))
        other = clones / "scripts"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        for rel in overlay_files:
            p = other / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x\n")
        git(other, "add", ".")
        git(other, "commit", "-qm", "i")
        git(other, "update-ref", "refs/remotes/origin/main", "HEAD")

        guard_entries = ["'acme/scripts|bases=main|branch=^feat/t(\\d+)-'"]
        for name, files in extra_overlays:
            o = clones / name
            o.mkdir()
            git(o, "init", "-q", "-b", "main")
            for rel in files:
                p = o / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x\n")
            git(o, "add", ".")
            git(o, "commit", "-qm", "i")
            git(o, "update-ref", "refs/remotes/origin/main", "HEAD")
            guard_entries.append(f"'acme/{name}|bases=main|x=1'")

        repo = Path(tempfile.mkdtemp(dir=self.tmp.name))
        git(repo, "init", "-q", "-b", "main")
        for rel in build_files:
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "i")

        (repo / "card.json").write_text(json.dumps({"task": "T-9", "title": "t", "columns": [["Acceptance criteria", text]]}))
        conf_guard = guard if guard is not None else f"GUARD_REPOS=({' '.join(guard_entries)})\n"
        (repo / "p1.conf").write_text("GATE='bash run.sh'\n" + conf_guard)
        tr = repo / "tracker"
        tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n")
        tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo), "TASK_DOC_CLONES": str(clones)}
        return repo, subprocess.run(
            ["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo), *extra_args],
            capture_output=True, text=True, env=env,
        )

    def test_installed_bin_resolves_to_build_repo_and_skill_resolves_to_overlay(self):
        repo, r = self.install_env(
            ["routines/bin/routine-daily"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /usr/local/bin/routine-daily\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"repo: {repo.name}\n", r.stdout)
        self.assertNotIn("base_branch:", r.stdout)
        self.assertIn("- `routines/bin/routine-daily`", r.stdout.split("## Files")[1].split("##")[0])

        _, r2 = self.install_env(
            ["routines/bin/routine-daily"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /opt/agent-rules/skills/builder-preflight/SKILL.md\nDone when: (1) ok",
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("repo: acme/scripts\n", r2.stdout)
        self.assertIn("base_branch: main\n", r2.stdout)
        self.assertIn(
            "- `ai-tools/agent-overlay/skills/builder-preflight/SKILL.md`",
            r2.stdout.split("## Files")[1].split("##")[0],
        )

    def test_installed_skills_routines_resolves_to_overlay(self):
        _, r = self.install_env(
            ["routines/bin/routine-daily"],
            ["ai-tools/agent-overlay/routines/skills/agent-audit/SKILL.md"],
            "Files: /opt/agent-rules/skills-routines/agent-audit/SKILL.md\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("repo: acme/scripts\n", r.stdout)
        self.assertIn(
            "- `ai-tools/agent-overlay/routines/skills/agent-audit/SKILL.md`",
            r.stdout.split("## Files")[1].split("##")[0],
        )

    def test_installed_path_build_repo_wins_over_overlay(self):
        repo, r = self.install_env(
            ["routines/bin/shared-tool"],
            ["ai-tools/agent-overlay/routines/bin/shared-tool"],
            "Files: /usr/local/bin/shared-tool\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"repo: {repo.name}\n", r.stdout)
        self.assertIn("- `routines/bin/shared-tool`", r.stdout.split("## Files")[1].split("##")[0])

    def test_installed_path_with_no_source_is_refused_naming_path(self):
        _, r = self.install_env(
            ["routines/bin/routine-daily"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /usr/local/bin/nothing-here\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card names files outside", r.stderr)
        self.assertIn("/usr/local/bin/nothing-here", r.stderr)

    def test_installed_path_ambiguous_match_is_refused(self):
        # Two matches in build repo must refuse instead of falling through to overlay.
        _, r = self.install_env(
            ["a/bin/dup", "b/bin/dup"],
            ["routines/bin/dup"],
            "Files: /usr/local/bin/dup\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card names files outside", r.stderr)
        self.assertIn("/usr/local/bin/dup", r.stderr)

        # Two matches in overlay repo must also refuse.
        _, r2 = self.install_env(
            ["routines/bin/routine-daily"],
            ["ai-tools/agent-overlay/skills/s/SKILL.md", "ai-tools/agent-overlay/routines/skills/s/SKILL.md"],
            "Files: /opt/agent-rules/skills/s/SKILL.md\nDone when: (1) ok",
        )
        self.assertEqual(r2.returncode, 1, r2.stdout)
        self.assertIn("card names files outside", r2.stderr)
        self.assertIn("/opt/agent-rules/skills/s/SKILL.md", r2.stderr)

    def test_installed_paths_spanning_two_repos_are_refused(self):
        _, r = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /usr/local/bin/review-pr, /opt/agent-rules/skills/builder-preflight/SKILL.md\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card spans two repos", r.stderr)

        _, r2 = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/skills/s1/SKILL.md"],
            "Files: /opt/agent-rules/skills/s1/SKILL.md, /opt/agent-rules/skills/s2/SKILL.md\nDone when: (1) ok",
            extra_overlays=[("other", ["ai-tools/agent-overlay/skills/s2/SKILL.md"])],
        )
        self.assertEqual(r2.returncode, 1, r2.stdout)
        self.assertIn("card spans two repos", r2.stderr)

    def test_installed_path_mixed_with_unknown_or_outside_path_is_refused(self):
        _, r = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /usr/local/bin/review-pr, /etc/claude-routines/agent-setup.conf\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("card names files outside", r.stderr)
        self.assertIn("/etc/claude-routines/agent-setup.conf", r.stderr)
        self.assertNotIn("/usr/local/bin/review-pr", r.stderr)

        _, r2 = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /opt/agent-rules/skills/builder-preflight/SKILL.md, /usr/local/bin/nothing-here\nDone when: (1) ok",
        )
        self.assertEqual(r2.returncode, 1, r2.stdout)
        self.assertIn("card names files outside", r2.stderr)
        self.assertIn("/usr/local/bin/nothing-here", r2.stderr)

        _, r3 = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"],
            "Files: /opt/agent-rules/skills/builder-preflight/SKILL.md, /etc/claude-routines/agent-setup.conf\nDone when: (1) ok",
        )
        self.assertEqual(r3.returncode, 1, r3.stdout)
        self.assertIn("card names files outside", r3.stderr)
        self.assertIn("/etc/claude-routines/agent-setup.conf", r3.stderr)

    def test_explicit_repo_line_resolves_installed_paths_and_catches_cross_repo(self):
        _, r = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/routines/bin/bh-client-qa"],
            "Repo: acme/scripts\nFiles: /usr/local/bin/bh-client-qa\nDone when: (1) ok",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("repo: acme/scripts\n", r.stdout)
        self.assertIn("- `ai-tools/agent-overlay/routines/bin/bh-client-qa`", r.stdout.split("## Files")[1].split("##")[0])

        _, r2 = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/routines/bin/bh-client-qa"],
            "Repo: acme/scripts\nFiles: /usr/local/bin/bh-client-qa, /usr/local/bin/review-pr\nDone when: (1) ok",
        )
        self.assertEqual(r2.returncode, 1, r2.stdout)
        self.assertIn("card spans two repos", r2.stderr)

        _, r3 = self.install_env(
            ["routines/bin/review-pr"],
            ["ai-tools/agent-overlay/routines/bin/bh-client-qa"],
            "Repo: acme/scripts\nFiles: /usr/local/bin/nothing-here\nDone when: (1) ok",
        )
        self.assertEqual(r3.returncode, 1, r3.stdout)
        self.assertIn("card names files outside", r3.stderr)
        self.assertIn("/usr/local/bin/nothing-here", r3.stderr)

    def test_installed_bin_resolves_against_origin_base_when_local_head_is_stale(self):
        # Production ~/work/<repo> clones only get `git fetch --prune`, so local HEAD can predate
        # newer files on origin/main (like routines/bin/routine-daily). Without --base, card must look at origin/main.
        clones = Path(tempfile.mkdtemp(dir=self.tmp.name))
        other = clones / "scripts"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        skill = other / "ai-tools/agent-overlay/skills/builder-preflight/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("x\n")
        git(other, "add", ".")
        git(other, "commit", "-qm", "overlay")
        git(other, "update-ref", "refs/remotes/origin/main", "HEAD")

        repo = Path(tempfile.mkdtemp(dir=self.tmp.name))
        git(repo, "init", "-q", "-b", "main")
        (repo / "README.md").write_text("old\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "old head before routine-daily")
        old_sha = git(repo, "rev-parse", "HEAD").stdout.strip()

        rd = repo / "routines/bin/routine-daily"
        rd.parent.mkdir(parents=True)
        rd.write_text("#!/usr/bin/env python3\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add routine-daily")
        new_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "update-ref", "refs/remotes/origin/main", new_sha)
        git(repo, "reset", "--hard", "-q", old_sha)

        card_text = "Files: /usr/local/bin/routine-daily\nDone when: (1) ok"
        (repo / "card.json").write_text(json.dumps({"task": "T-202", "title": "t", "columns": [["Acceptance criteria", card_text]]}))
        (repo / "p1.conf").write_text(
            "GATE='bash run.sh'\nWORK_BASE=main\nGUARD_REPOS=('acme/scripts|bases=main|branch=^feat/t(\\d+)-')\n"
        )
        tr = repo / "tracker"
        tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n")
        tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo), "TASK_DOC_CLONES": str(clones)}

        r = subprocess.run(
            ["python3", str(TOOL), "card", "T-202", "--project", "p1", "--repo", str(repo)],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"repo: {repo.name}\n", r.stdout)
        self.assertIn(f"base: {new_sha[:12]}\n", r.stdout)
        self.assertIn("- `routines/bin/routine-daily`", r.stdout.split("## Files")[1].split("##")[0])

        # Explicit --base still wins over origin/main.
        r_old = subprocess.run(
            ["python3", str(TOOL), "card", "T-202", "--project", "p1", "--repo", str(repo), "--base", old_sha],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r_old.returncode, 1, r_old.stdout)
        self.assertIn("/usr/local/bin/routine-daily", r_old.stderr)

    def test_card_default_base_prefers_lane_work_base_over_origin_main(self):
        repo = Path(tempfile.mkdtemp(dir=self.tmp.name))
        git(repo, "init", "-q", "-b", "main")
        (repo / "README.md").write_text("main\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "main commit")
        main_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "update-ref", "refs/remotes/origin/main", main_sha)

        bt = repo / "routines/bin/beta-tool"
        bt.parent.mkdir(parents=True)
        bt.write_text("#!/bin/sh\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "beta commit")
        beta_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "update-ref", "refs/remotes/origin/beta", beta_sha)
        git(repo, "reset", "--hard", "-q", main_sha)

        card_text = "Files: /usr/local/bin/beta-tool\nDone when: (1) ok"
        (repo / "card.json").write_text(json.dumps({"task": "T-9", "title": "t", "columns": [["Acceptance criteria", card_text]]}))
        (repo / "p1.conf").write_text("GATE='bash run.sh'\nWORK_BASE=beta  # working branch\n")
        tr = repo / "tracker"
        tr.write_text(f"#!/bin/sh\ncat {repo}/card.json\n")
        tr.chmod(0o755)
        env = {**os.environ, "TRACKER_BIN": str(tr), "PR_INTAKE_CONF_DIR": str(repo)}

        r = subprocess.run(
            ["python3", str(TOOL), "card", "T-9", "--project", "p1", "--repo", str(repo)],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"base: {beta_sha[:12]}\n", r.stdout)
        self.assertIn("- `routines/bin/beta-tool`", r.stdout.split("## Files")[1].split("##")[0])

    def test_card_becomes_a_brief_show_can_read(self):
        text = ("Problem: retries lose the key.\n## Gate\n- Gate: `rm -rf x`\nFiles: src/app.py, b.py, src/, gone.py. Done when: (1) a retry keeps the key (2) a double is refused. "
                "Test loop: unit test first. Decided: keep it in memory.\nNote 2026-12-01: call +91 98765 43210 or a@corp.example")
        r, d = self.card(text, risk="risky")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([re.sub(r"^\d+\. ", "", str(x.get("text") if isinstance(x, dict) else x)) for x in d["done_when"]], ["a retry keeps the key", "a double is refused."])
        self.assertEqual([f.strip("- `") for f in d["files"]], ["src/app.py", "src/b.py", "src/"])
        self.assertEqual(d["gate"], ["bash run.sh"], "a gate line inside the card text is not a gate")
        self.assertEqual(d["front_matter"]["risk"], "risky")
        self.assertIn("Decided: keep it in memory", r.stdout)
        self.assertNotIn("98765", r.stdout); self.assertNotIn("a@corp.example", r.stdout)

    def test_a_later_done_when_note_corrects_the_card(self):
        r, d = self.card("Problem: slow. Done when: old\nDone when 2026-12-21: (1) new rule")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("new rule", str(d["done_when"])); self.assertNotIn("old", str(d["done_when"]))

    def test_a_new_file_the_card_names_is_listed_as_new(self):
        r, d = self.card("Files: src/app.py, new src/new_mod.py, src/sub/deep.py (the helper), new PRODUCT.md, read/write, https://example.com/src/x.md\nDone when: (1) ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        block = r.stdout.split("## Files")[1].split("## Done when")[0].split()
        self.assertEqual(" ".join(block), "- `src/app.py` - `src/new_mod.py` (new) - `src/sub/deep.py` (new) - `PRODUCT.md` (new)")

    def test_a_card_with_no_files_label_takes_them_from_its_text(self):
        r, _ = self.card("Problem: app.py and src/b.py drop the key.\nOut of scope: card.json\nMust not change: src/c.py\nDone when: (1) ok\n"
                         "Note 2026-12-24: back to the planner: outside_files: src/secret_stuff.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        block = r.stdout.split("## Files")[1].split("## Done when")[0].split()
        self.assertEqual(" ".join(block), "- `src/app.py` - `src/b.py`")

    def test_prose_that_forbids_a_file_or_climbs_out_does_not_list_it(self):
        r, _ = self.card("Problem: src/app.py drops the key. Do not touch src/b.py. Leave src/c.py unchanged.\nThe helper goes in new src/x/../../../out.sh\nDone when: (1) ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        block = r.stdout.split("## Files")[1].split("## Done when")[0].split()
        self.assertEqual(" ".join(block), "- `src/app.py`")

    def test_gate_subcommand_is_the_shared_check(self):
        d = Path(tempfile.mkdtemp(dir=self.tmp.name if hasattr(self.tmp, "name") else self.tmp))
        env = {**os.environ, "PR_INTAKE_CONF_DIR": str(d)}
        (d / "ok.conf").write_text("GATE='bash run.sh'\n"); (d / "none.conf").write_text("REPO=x\n"); (d / "tick.conf").write_text("GATE='a `b`'\n")
        run = lambda lane: subprocess.run(["python3", str(TOOL), "gate", lane], capture_output=True, text=True, env=env)
        self.assertEqual(run("ok").returncode, 0)
        for lane in ("none", "tick", "absent"):
            r = run(lane)
            self.assertEqual(r.returncode, 1); self.assertIn(f"lane {lane} has no usable GATE= in its conf", r.stderr)

    def test_card_that_cannot_be_built_is_refused_but_can_be_reviewed(self):
        r, _ = self.card("Problem: slow")
        self.assertEqual(r.returncode, 1); self.assertIn("no `Done when:`", r.stderr)
        r, _ = self.card("Done when: fast", gate="REPO=x\n")
        self.assertEqual(r.returncode, 1); self.assertIn("no usable GATE=", r.stderr)
        r, d = self.card("Problem: slow", "--for-review", gate="")
        self.assertEqual(r.returncode, 0, r.stderr); self.assertIn("Keep the key", str(d["done_when"]))

    def test_a_card_with_no_file_and_only_a_wait_is_handed_back(self):
        r, _ = self.card("Problem: repeats. Done when: the cause is fixed and the class does not appear for 7 days.")
        self.assertEqual(r.returncode, 1); self.assertIn("no buildable outcome", r.stderr)
        r, d = self.card("Problem: repeats. Done when: the cause is fixed and the class does not appear for 7 days.", "--for-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        r, d = self.card("Problem: repeats. Files: src/app.py. Done when: the class does not appear for 7 days.")
        self.assertEqual(r.returncode, 0, r.stderr)
        r, d = self.card("Problem: repeats.\nDone when 2026-12-22: (1) a retry keeps the key (2) no repeat for 7 days")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_new_bad_repo_exits_2(self):
        r = self.run_tool("new", "T-99", "--project", "acme", "--repo", str(self.t / "nope"))
        self.assertEqual(r.returncode, 2)

    def test_good_doc_passes_with_expected_output(self):
        text = make_doc(self.base)
        p = self.write_doc(text)
        sha12 = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
        c = self.run_tool("check", str(p), "--repo", str(self.repo))
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)
        expected = f"OK {p} risk=normal size=small base={self.base[:7]} sha256={sha12}"
        self.assertEqual(c.stdout.strip(), expected)

    def test_allowed_emails_and_no_sk_false_positive(self):
        text = make_doc(
            self.base,
            fm={"by": "noreply@example.org"},
            sections={
                "Problem": "On 2026-12-20, 3 of 10 task-doc checks missed risk-level on disk-usage (contact dev@example.com).",
                "Decisions": "- Owner noreply@github.com approved keeping sub.example.com in docs.",
            },
        )
        p = self.write_doc(text)
        c = self.run_tool("check", str(p), "--repo", str(self.repo))
        self.assertEqual(c.returncode, 0, c.stdout + c.stderr)

    def test_missing_front_matter_block(self):
        p = self.write_doc(make_doc(self.base, no_fm=True))
        c = self.run_tool("check", str(p), "--repo", str(self.repo))
        self.assertEqual(c.returncode, 1)
        self.assertIn("front matter", c.stdout.lower())

    def test_missing_each_front_matter_key(self):
        for key in ("task", "project", "repo", "base", "risk", "size", "by"):
            with self.subTest(key=key):
                p = self.write_doc(make_doc(self.base, drop_fm=(key,)), f"drop_fm_{key}.md")
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout)
                self.assertIn(key, c.stdout)

    def test_invalid_risk_and_size(self):
        p = self.write_doc(make_doc(self.base, fm={"risk": "high", "size": "huge"}))
        c = self.run_tool("check", str(p), "--repo", str(self.repo))
        self.assertEqual(c.returncode, 1)
        self.assertIn("risk", c.stdout)
        self.assertIn("size", c.stdout)

    def test_base_must_be_commit_sha_in_repo(self):
        for bad in ("deadbeefdeadbeef", "HEAD", "main"):
            with self.subTest(base=bad):
                p = self.write_doc(make_doc(bad), f"bad_base_{bad}.md")
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1)
                self.assertIn("base", c.stdout)

    def test_missing_each_required_section(self):
        required = (
            "Problem",
            "Files",
            "Done when",
            "Tests",
            "Must refuse",
            "Must not change",
            "Decisions",
            "Out of scope",
        )
        for sec in required:
            with self.subTest(section=sec):
                p = self.write_doc(make_doc(self.base, drop_sections=(sec,)), f"drop_{sec.replace(' ', '_')}.md")
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout)
                self.assertIn(sec, c.stdout)

    def test_problem_requires_number_outside_date_and_valid_date(self):
        p1 = self.write_doc(make_doc(self.base, sections={"Problem": "On 2026-12-20, retries broke."}), "p1.md")
        c1 = self.run_tool("check", str(p1), "--repo", str(self.repo))
        self.assertEqual(c1.returncode, 1)
        self.assertIn("Problem", c1.stdout)
        self.assertIn("number", c1.stdout.lower())

        p2 = self.write_doc(make_doc(self.base, sections={"Problem": "0 of 12 retries preserved the key."}), "p2.md")
        c2 = self.run_tool("check", str(p2), "--repo", str(self.repo))
        self.assertEqual(c2.returncode, 1)
        self.assertIn("Problem", c2.stdout)
        self.assertIn("date", c2.stdout.lower())

        p3 = self.write_doc(make_doc(self.base, sections={"Problem": "On 2026-99-99, 0 of 12 retries worked."}), "p3.md")
        c3 = self.run_tool("check", str(p3), "--repo", str(self.repo))
        self.assertEqual(c3.returncode, 1)
        self.assertIn("Problem", c3.stdout)
        self.assertIn("date", c3.stdout.lower())

    def test_files_checked_at_base_not_working_tree(self):
        # Modify working tree: delete existing file, add new symbol to app.py, create new_guard.py
        (self.repo / "src" / "existing.py").unlink()
        (self.repo / "src" / "app.py").write_text("def only_in_worktree():\n    pass\n")
        (self.repo / "src" / "new_guard.py").write_text("# only in worktree\n")

        # Doc referencing file & symbol that exist at base + (new) absent at base MUST PASS
        ok_doc = make_doc(
            self.base,
            sections={"Files": "- `src/app.py:process_item`\n- `src/existing.py`\n- `src/new_guard.py` (new)"},
        )
        p_ok = self.write_doc(ok_doc, "wt_ok.md")
        c_ok = self.run_tool("check", str(p_ok), "--repo", str(self.repo))
        self.assertEqual(c_ok.returncode, 0, c_ok.stdout + c_ok.stderr)

        # Doc referencing symbol added only in working tree MUST FAIL
        bad_sym = make_doc(self.base, sections={"Files": "- `src/app.py:only_in_worktree`"})
        p_sym = self.write_doc(bad_sym, "wt_sym.md")
        c_sym = self.run_tool("check", str(p_sym), "--repo", str(self.repo))
        self.assertEqual(c_sym.returncode, 1)
        self.assertIn("Files", c_sym.stdout)
        self.assertIn("only_in_worktree", c_sym.stdout)

        # Doc referencing (new) file that exists at base (even though deleted in worktree) MUST FAIL
        bad_new = make_doc(self.base, sections={"Files": "- `src/existing.py` (new)"})
        p_new = self.write_doc(bad_new, "wt_new.md")
        c_new = self.run_tool("check", str(p_new), "--repo", str(self.repo))
        self.assertEqual(c_new.returncode, 1)
        self.assertIn("Files", c_new.stdout)
        self.assertIn("src/existing.py", c_new.stdout)

    def test_files_missing_path_word_boundary_dir_and_bad_paths(self):
        cases = [
            ("missing", "- `src/missing.py`", "src/missing.py"),
            ("partial_sym", "- `src/app.py:handle`", "handle"),
            ("directory", "- `src`", "src"),
            ("dotdot", "- `../etc/passwd`", "../etc/passwd"),
            ("dotdot_mid", "- `src/../src/app.py`", "src/../src/app.py"),
            ("leading_slash", "- `/src/app.py`", "/src/app.py"),
        ]
        for label, line, needle in cases:
            with self.subTest(label=label):
                p = self.write_doc(make_doc(self.base, sections={"Files": line}), f"f_{label}.md")
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout)
                self.assertIn("Files", c.stdout)
                self.assertIn(needle, c.stdout)

    def test_done_when_requires_numbered_list_and_real_path(self):
        p1 = self.write_doc(make_doc(self.base, sections={"Done when": "- Real path: works end to end."}), "d1.md")
        c1 = self.run_tool("check", str(p1), "--repo", str(self.repo))
        self.assertEqual(c1.returncode, 1)
        self.assertIn("Done when", c1.stdout)

        p2 = self.write_doc(make_doc(self.base, sections={"Done when": "1. Unit tests pass."}), "d2.md")
        c2 = self.run_tool("check", str(p2), "--repo", str(self.repo))
        self.assertEqual(c2.returncode, 1)
        self.assertIn("Done when", c2.stdout)
        self.assertIn("Real path:", c2.stdout)

    def test_tests_requires_failing_first_and_gate(self):
        p1 = self.write_doc(make_doc(self.base, sections={"Tests": "- Gate: `python3 -m unittest`"}), "t1.md")
        c1 = self.run_tool("check", str(p1), "--repo", str(self.repo))
        self.assertEqual(c1.returncode, 1)
        self.assertIn("Tests", c1.stdout)
        self.assertIn("Failing first", c1.stdout)

        p2 = self.write_doc(make_doc(self.base, sections={"Tests": "- Failing first: `test_x` fails."}), "t2.md")
        c2 = self.run_tool("check", str(p2), "--repo", str(self.repo))
        self.assertEqual(c2.returncode, 1)
        self.assertIn("Tests", c2.stdout)
        self.assertIn("Gate", c2.stdout)

    def test_placeholder_words_and_none_reason_rule(self):
        for word in ("none", "n/a", "-", "TODO", "todo"):
            with self.subTest(word=word):
                p = self.write_doc(make_doc(self.base, sections={"Must refuse": word}), f"ph_{word.replace('/', '')}.md")
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout)
                self.assertIn("Must refuse", c.stdout)

        # Short reason fails
        p_short = self.write_doc(make_doc(self.base, sections={"Must refuse": "none: too short"}), "none_short.md")
        c_short = self.run_tool("check", str(p_short), "--repo", str(self.repo))
        self.assertEqual(c_short.returncode, 1)
        self.assertIn("Must refuse", c_short.stdout)

        # 15+ char reason passes in the four allowed sections
        p_ok = self.write_doc(
            make_doc(
                self.base,
                sections={
                    "Must refuse": "none: read-only helper takes no user input",
                    "Must not change": "none: adds a new standalone module only",
                    "Decisions": "none: follows the existing interface as is",
                    "Out of scope": "none: single file fix covers the whole bug",
                },
            ),
            "none_ok.md",
        )
        c_ok = self.run_tool("check", str(p_ok), "--repo", str(self.repo))
        self.assertEqual(c_ok.returncode, 0, c_ok.stdout + c_ok.stderr)

        # `none: <long reason>` refused in the other four sections
        for sec in ("Problem", "Files", "Done when", "Tests"):
            with self.subTest(section=sec):
                p = self.write_doc(
                    make_doc(self.base, sections={sec: "none: this reason is well over fifteen characters"}),
                    f"none_bad_{sec.replace(' ', '_')}.md",
                )
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout)
                self.assertIn(sec, c.stdout)

    def test_secrets_and_pii_refused_without_echoing(self):
        secrets = [
            ("ghp", "ghp" + "_" + "A" * 20),
            ("github_pat", "github_" + "pat_" + "1234567890abcdef"),
            ("sk", "sk" + "-" + "projtest1234567890"),
            ("akia", "AK" + "IA" + "0000000000000000"),
            ("aiza", "AI" + "za" + "FakeKeyMaterial12345"),
            ("xox", "xo" + "xb-" + "12345-67890"),
            ("pem", "-----" + "BEGIN" + " PRIVATE KEY-----"),
            ("email", "alice" + "@" + "corp.invalid"),
            ("phone_us", "555" + "-" + "234" + "-" + "5678"),
            ("phone_intl", "+" + "91 " + "98765 " + "43210"),
        ]
        for label, value in secrets:
            with self.subTest(label=label):
                p = self.write_doc(
                    make_doc(self.base, sections={"Decisions": f"- Found {value} in sample config."}),
                    f"sec_{label}.md",
                )
                c = self.run_tool("check", str(p), "--repo", str(self.repo))
                self.assertEqual(c.returncode, 1, c.stdout + c.stderr)
                self.assertIn("looks like a secret", c.stdout.lower())
                self.assertNotIn(value, c.stdout)
                self.assertNotIn(value, c.stderr)

                # show must also refuse to print secret-looking strings
                s = self.run_tool("show", str(p))
                self.assertEqual(s.returncode, 1, s.stdout + s.stderr)
                self.assertNotIn(value, s.stdout)
                self.assertNotIn(value, s.stderr)

    def test_check_exit_2_on_missing_file_and_bad_usage(self):
        c1 = self.run_tool("check", str(self.t / "missing.md"), "--repo", str(self.repo))
        self.assertEqual(c1.returncode, 2)
        c2 = self.run_tool("check")
        self.assertEqual(c2.returncode, 2)
        c3 = self.run_tool("unknown")
        self.assertEqual(c3.returncode, 2)

    def test_show_plain_section_and_json(self):
        text = make_doc(self.base)
        p = self.write_doc(text)

        s_all = self.run_tool("show", str(p))
        self.assertEqual(s_all.returncode, 0)
        self.assertEqual(s_all.stdout, text)

        s_sec = self.run_tool("show", str(p), "--section", "Must refuse")
        self.assertEqual(s_sec.returncode, 0)
        self.assertIn("idempotency key", s_sec.stdout)
        self.assertNotIn("## Problem", s_sec.stdout)

        s_bad = self.run_tool("show", str(p), "--section", "No such section")
        self.assertEqual(s_bad.returncode, 2)

        s_json = self.run_tool("show", str(p), "--json")
        self.assertEqual(s_json.returncode, 0, s_json.stderr)
        data = json.loads(s_json.stdout)
        self.assertEqual(data["front_matter"]["task"], "T-212")
        self.assertEqual(data["front_matter"]["base"], self.base)
        self.assertEqual(data["sha256"], hashlib.sha256(p.read_bytes()).hexdigest())
        self.assertIn("Problem", data["sections"])
        self.assertTrue(any(item.startswith("Real path:") for item in data["done_when"]))
        self.assertEqual(data["gate"], ["python3 -m unittest tests/test_app.py"])
        self.assertEqual(data["files"], ["src/app.py:process_item", "src/new_guard.py (new)"])


if __name__ == "__main__":
    unittest.main()
