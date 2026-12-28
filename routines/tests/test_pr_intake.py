#!/usr/bin/env python3
"""Tests for routines/bin/pr-intake (T-241): fake gh, review-pr, model-for, pr-watch, tracker, runs, task-doc and a real git repo.
No network, no sudo, no tokens. Usage: python3 routines/tests/test_pr_intake.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
PR_INTAKE = BIN / "pr-intake"

GH = r'''#!/usr/bin/env python3
import json, os, sys
F = os.environ["FAKE"]
a = sys.argv[1:]
open(F + "/calls.log", "a").write("gh " + " ".join(a) + "\n")
def out(name, default):
    p = F + "/" + name
    print(open(p).read() if os.path.exists(p) else json.dumps(default))
if a[:2] == ["pr", "ready"]:
    sys.exit(0)
if a[0] == "api":
    path = next(x for x in a[1:] if not x.startswith("-") and not x.startswith("Accept")).split("?")[0]
    parts = path.split("/")
    if "/contents/" in path:  # the tracker repo's files, raw
        p = F + "/tracker-repo/" + path.split("/contents/", 1)[1]
        if not os.path.exists(p):
            print("Not Found", file=sys.stderr); sys.exit(1)
        sys.stdout.write(open(p).read()); sys.exit(0)
    if path.endswith("/pulls"): out("pulls.json", [])
    elif parts[-1] == "status": out("status-%s.json" % parts[-2], {"state": "pending", "statuses": []})
    elif parts[-1] == "check-runs": out("checks.json", {"check_runs": []})
    elif parts[-1] == "files": out("files-%s.json" % parts[-2], [{"filename": "a.py"}])
    elif parts[-1] == "commits": out("commits-%s.json" % parts[-2], [{"commit": {"message": "x"}}])
    else: print("{}")
    sys.exit(0)
sys.exit(0)
'''
REVIEW_PR = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
F = os.environ["FAKE"]
a = sys.argv[1:]
open(F + "/calls.log", "a").write("review-pr " + " ".join(a) + " MFR=" + os.environ.get("MODEL_FOR_REPO", "") + " MFH=" + os.environ.get("MODEL_FOR_HARNESS", "") + "\n")
if "--dir" in a:
    sha = subprocess.run(["git", "-C", a[a.index("--dir") + 1], "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
else:  # card mode: no checkout, the PR's head sha is told by the test
    sha = open(F + "/headsha-" + a[a.index("--pr") + 1]).read().strip()
n = int(open(F + "/rp-runs").read()) + 1 if os.path.exists(F + "/rp-runs") else 1
open(F + "/rp-runs", "w").write(str(n))
if os.path.exists(F + "/rp-capped"):
    print(json.dumps({"verdict": "capped", "error": "4 failed reviews on proj T-5"})); sys.exit(5)
if os.path.exists(F + "/rp-fail"):  # the first N runs give no verdict
    if n <= int(open(F + "/rp-fail").read()):
        why = open(F + "/rp-why").read() if os.path.exists(F + "/rp-why") else "boom stderr"
        if os.path.exists(F + "/rp-exit3"):
            print(json.dumps({"error": why, "status": open(F + "/rp-exit3").read()})); sys.exit(3)
        print(why, file=sys.stderr); sys.exit(4)
v = open(F + "/verdict").read().strip() if os.path.exists(F + "/verdict") else "pass"
json.dump({"state": "success" if v == "pass" else "failure", "statuses": [{"context": "routine/review", "state": "success" if v == "pass" else "failure", "description": "review-pr: %s (opus-5; built by x)" % v}]}, open(F + "/status-%s.json" % sha, "w"))
print(json.dumps({"verdict": v, "sha": sha, "model": "opus-5", "harness": "claude",
                  "findings": [{"severity": "blocker", "file": "a.py", "line": 3, "problem": "boom", "scenario": "x"}] if v == "fail" else []}))
sys.exit(0 if v == "pass" else 1)
'''
MODEL_FOR = r'''#!/usr/bin/env python3
import json, os, sys
F = os.environ["FAKE"]
a = sys.argv[1:]
open(F + "/calls.log", "a").write("model-for " + " ".join(a) + " MFR=" + os.environ.get("MODEL_FOR_REPO", "") + " MFH=" + os.environ.get("MODEL_FOR_HARNESS", "") + "\n")
by = a[a.index("--built-by") + 1].lower() if "--built-by" in a else ""
if "norev" in by:
    print("model-for: no reviewer model available distinct from --built-by", file=sys.stderr); sys.exit(2)
risky = a[a.index("--risk") + 1] == "risky" or ("--paths" in a and any("auth" in p for p in a[a.index("--paths") + 1:]))
chain = ["opus", "sonnet"] if risky else ["sonnet", "haiku", "opus"]
chain = [m for m in chain if m not in by]
if "--after" in a:
    i = chain.index(a[a.index("--after") + 1]) if a[a.index("--after") + 1] in chain else len(chain)
    chain = chain[i + 1:]
if not chain:
    print("model-for: no fallback", file=sys.stderr); sys.exit(2)
print(json.dumps({"harness": "claude", "model": chain[0], "effort": None, "next": None}))
'''
SWITCH = r'''#!/usr/bin/env python3
import os, sys
F = os.environ["FAKE"]
p = F + "/runner"
print(open(p).read().strip() if os.path.exists(p) else "claude")
'''
GENERIC = r'''#!/usr/bin/env python3
import os, sys
F = os.environ["FAKE"]
n = os.path.basename(sys.argv[0])
a = sys.argv[1:]
open(F + "/calls.log", "a").write(n + " " + " ".join(a) + "\n")
if n == "tracker" and a and a[0] == "show":
    p = F + "/show-%s.json" % a[1]
    if not os.path.exists(p):
        print("tracker: no such task", file=sys.stderr); sys.exit(2)
    print(open(p).read())
if n == "task-doc":
    print(open(F + "/doc.json").read() if os.path.exists(F + "/doc.json") else '{"front_matter": {"risk": "normal", "size": "normal"}}')
'''


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class PrIntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = t = Path(tmp.name)
        self.fake = t / "fake"
        self.fake.mkdir()
        for name, src in (("gh", GH), ("review-pr", REVIEW_PR), ("model-for", MODEL_FOR), ("pr-watch", GENERIC),
                          ("tracker", GENERIC), ("runs", GENERIC), ("task-doc", GENERIC), ("routine-switch", SWITCH)):
            p = self.fake / name
            p.write_text(src)
            p.chmod(0o755)
        self.origin, self.clone = t / "origin", t / "clone"
        self.origin.mkdir()
        sh("git", "init", "-q", "-b", "main", cwd=self.origin)
        for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
            sh("git", "config", k, v, cwd=self.origin)
        (self.origin / "README").write_text("x\n")
        sh("git", "add", "-A", cwd=self.origin)
        sh("git", "commit", "-qm", "base", cwd=self.origin)
        sh("git", "clone", "-q", str(self.origin), str(self.clone))
        self.conf = t / "conf"
        self.conf.mkdir()
        self.write_conf("proj", "")
        self.state = t / "state"
        self.env = dict({k: v for k, v in os.environ.items() if k not in ("MODEL_FOR_HARNESS", "AGENT_ACCOUNT_FIRST")}, FAKE=str(self.fake), PR_INTAKE_CONF_DIR=str(self.conf), PR_INTAKE_STATE_DIR=str(self.state),
                        GH_BIN=str(self.fake / "gh"), REVIEW_PR_BIN=str(self.fake / "review-pr"), MODEL_FOR_BIN=str(self.fake / "model-for"),
                        PR_WATCH_BIN=str(self.fake / "pr-watch"), TRACKER_BIN=str(self.fake / "tracker"), RUNS_BIN=str(self.fake / "runs"),
                        TASK_DOC_BIN=str(self.fake / "task-doc"), ROUTINE_SWITCH_BIN=str(self.fake / "routine-switch"))
        (self.fake / "calls.log").write_text("")

    def write_conf(self, name, extra):
        (self.conf / f"{name}.conf").write_text(
            f"TRACKER_REPO=acme/tracker\nCODE_REPO=acme/code\nWORK_BASE=main\nREPO_DIR={self.clone}\n{extra}\n")

    def push(self, branch, n, doc=True, content="1"):
        """Commit on `branch` in origin and point refs/pull/<n>/head at it; returns the sha."""
        sh("git", "checkout", "-q", "-B", branch, "main", cwd=self.origin)
        (self.origin / "docs").mkdir(exist_ok=True)
        (self.origin / "docs" / "T-doc.md").write_text(content + branch)
        sh("git", "add", "-A", cwd=self.origin)
        sh("git", "commit", "-qm", "work " + content, cwd=self.origin)
        sha = sh("git", "rev-parse", "HEAD", cwd=self.origin)
        sh("git", "update-ref", f"refs/pull/{n}/head", sha, cwd=self.origin)
        sh("git", "checkout", "-q", "main", cwd=self.origin)
        return sha

    def pr(self, n, branch, sha, **kw):
        d = {"number": n, "draft": False, "labels": [], "base": {"ref": "main"}, "head": {"ref": branch, "sha": sha, "repo": {"full_name": "acme/code"}}}
        d.update(kw)
        return d

    def set_prs(self, *prs):
        (self.fake / "pulls.json").write_text(json.dumps(list(prs)))

    def row(self, task, agent="claude/sonnet-5-5@vps", doc="docs/T-doc.md"):
        (self.fake / f"show-{task}.json").write_text(json.dumps({"task": task, "columns": [["Agent", agent], ["Doc", doc]]}))
        if doc:  # the row's Doc is a path in TRACKER_REPO
            d = self.fake / "tracker-repo" / doc
            d.parent.mkdir(parents=True, exist_ok=True)
            d.write_text(f"---\ntask: {task}\n---\n# {task}\n")

    def tick(self):
        return subprocess.run([sys.executable, str(PR_INTAKE)], env=self.env, capture_output=True, text=True)

    def calls(self, prefix=""):
        return [l for l in (self.fake / "calls.log").read_text().splitlines() if l.startswith(prefix)]

    def clear(self):
        (self.fake / "calls.log").write_text("")

    # --- the real path: pass, fail, again
    def test_pass_marks_ready_registers_records_and_second_tick_is_quiet(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha, draft=True))
        self.row("T-241")
        (self.fake / "commits-7.json").write_text(json.dumps([{"commit": {"message": "feat: x\n\nCo-Authored-By: Claude Sonnet 5.5 <noreply@example.invalid>\nClaude-Session: https://example.invalid/s/1"}}]))
        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rev = self.calls("review-pr")
        self.assertEqual(len(rev), 1, rev)
        for part in ("--pr 7", "--repo acme/code", "--post", "--built-by", "--doc", "--ledger-project", "--ledger-task"):
            self.assertIn(part, rev[0])
        mf = self.calls("model-for")
        self.assertTrue(all("--step review" in c and "--built-by claude/sonnet-5-5@vps" in c for c in mf), mf)
        self.assertTrue(any("--paths a.py" in c for c in mf), mf)
        self.assertEqual(self.calls("gh pr ready"), ["gh pr ready 7 -R acme/code"])
        self.assertEqual(self.calls("pr-watch"), ["pr-watch add 7 -R acme/code --then merge --task T-241 --project proj"])
        rv = self.calls("tracker reviewed")
        self.assertEqual(len(rv), 1)
        self.assertIn("T-241", rv[0]); self.assertIn("--verdict pass", rv[0]); self.assertIn(f"--sha {sha}", rv[0]); self.assertIn("claude/opus-5@", rv[0])
        runs = self.calls("runs")
        self.assertEqual(len(runs), 1)
        for part in ("add --step build", "--task T-241", "--project proj", "--harness claude", "--model sonnet-5-5", "--pr 7", "--verdict pass"):
            self.assertIn(part, runs[0])
        self.assertFalse([c for c in self.calls() if "merge" in c and not c.startswith("pr-watch")], "no merge call from pr-intake")
        self.clear()
        r = self.tick()
        self.assertEqual(r.returncode, 0)
        self.assertEqual([c for c in self.calls() if not c.startswith(("gh api", "tracker show"))], [])

    def test_fail_notes_findings_and_nothing_else(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha, draft=True))
        self.row("T-241")
        (self.fake / "verdict").write_text("fail")
        self.assertEqual(self.tick().returncode, 0)
        notes = self.calls("tracker note")
        self.assertEqual(len(notes), 1)
        self.assertIn("T-241", notes[0]); self.assertIn("boom", notes[0]); self.assertIn("a.py:3", notes[0])
        self.assertEqual(self.calls("gh pr ready"), [])
        self.assertEqual(self.calls("pr-watch"), [])
        self.assertEqual(self.calls("tracker reviewed"), [])
        self.clear()
        self.tick()
        self.assertEqual(self.calls("review-pr"), [])
        self.assertEqual(self.calls("tracker note"), [])

    def test_new_push_gets_a_new_review(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241")
        self.tick()
        sha2 = self.push("feat/t241-x", 7, content="2")
        self.set_prs(self.pr(7, "feat/t241-x", sha2))
        self.clear()
        self.tick()
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertEqual(self.calls("gh pr ready"), [])  # already ready
        self.assertEqual(len(self.calls("runs")), 0, "one ledger row per PR")

    def test_no_trailers_is_external(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", agent="")
        self.tick()
        r = self.calls("runs")[0]
        self.assertIn("--harness external", r); self.assertIn("--model external", r)

    # --- must refuse
    def test_refused_prs_are_untouched(self):
        s1, s2, s3, s4, s5 = (self.push(b, n) for b, n in (("feat/t1-a", 1), ("feat/t2-a", 2), ("chore/promote-x", 3), ("feat/t4-a", 4), ("wip/foo", 5)))
        s6, s7 = self.push("feat/t6-a", 6), self.push("feat/t7-a", 7)
        self.set_prs(
            self.pr(1, "feat/t1-a", s1, head={"ref": "feat/t1-a", "sha": s1, "repo": {"full_name": "fork/code"}}),
            self.pr(2, "feat/t2-a", s2, labels=[{"name": "hold"}]),
            self.pr(3, "chore/promote-x", s3),
            self.pr(4, "feat/t4-a", s4),  # no tracker row
            self.pr(5, "wip/foo", s5),
            self.pr(6, "feat/t6-a", s6, base={"ref": "beta"}),
            self.pr(7, "feat/t7-a", s7, labels=[{"name": "do-not-merge"}]))
        for t in ("T-1", "T-2", "T-3", "T-6", "T-7"):
            self.row(t)
        self.assertEqual(self.tick().returncode, 0)
        self.assertEqual([c for c in self.calls() if not c.startswith(("gh api", "tracker show"))], [])

    def test_existing_status_red_checks_and_paused_conf_are_skipped(self):
        s1, s2 = self.push("feat/t1-a", 1), self.push("feat/t2-a", 2)
        self.set_prs(self.pr(1, "feat/t1-a", s1), self.pr(2, "feat/t2-a", s2))
        self.row("T-1"); self.row("T-2")
        (self.fake / f"status-{s1}.json").write_text(json.dumps({"state": "success", "statuses": [{"context": "routine/review", "state": "success", "description": "review-pr: pass (opus-5; built by sonnet)"}]}))
        (self.fake / "checks.json").write_text(json.dumps({"check_runs": [{"name": "ci", "status": "completed", "conclusion": "failure"}]}))
        self.tick()
        self.assertEqual(self.calls("review-pr"), [])
        def running(hours):
            began = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
            (self.fake / "checks.json").write_text(json.dumps({"check_runs": [{"name": "ci", "status": "in_progress", "conclusion": None, "started_at": began}]}))
        running(1)
        self.tick()
        self.assertEqual(self.calls("review-pr"), [], "CI still runs: no review yet (T-366)")
        running(25)
        self.tick()  # a check stuck for a day holds nothing: #2 is reviewed, #1 already has its status
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.write_conf("proj", "PAUSED=1")
        self.clear()
        self.state.rename(self.t / "state-old")
        self.tick()
        self.assertEqual(self.calls("review-pr"), [])

    def test_no_reviewer_left_skips_and_notes_once(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", agent="claude/NOREV@vps")
        self.tick(); self.tick()
        self.assertEqual(self.calls("review-pr"), [])
        self.assertEqual(len(self.calls("tracker note")), 1)

    def test_risky_paths_use_the_risky_chain(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241")
        (self.fake / "files-7.json").write_text(json.dumps([{"filename": "src/auth/login.py"}]))
        self.tick()
        self.assertIn("--risk risky", self.calls("review-pr")[0])

    def test_real_conf_shape_clone_from_repo_and_doc_from_tracker(self):
        """Live confs carry REPO=<name> (clone at ~/work/<name>), not REPO_DIR, and the row's Doc lives in TRACKER_REPO."""
        home = self.t / "home"
        (home / "work").mkdir(parents=True)
        sh("git", "clone", "-q", str(self.origin), str(home / "work" / "code"))
        (self.conf / "proj.conf").write_text("TRACKER_REPO=acme/tracker\nCODE_REPO=acme/code\nWORK_BASE=main\nREPO=code\n")
        self.env["HOME"] = str(home)
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", doc="docs/agent-setup/T-241.md")
        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.calls("review-pr")), 1, r.stdout + "\n".join(self.calls()))
        self.assertIn("gh api -H Accept: application/vnd.github.raw repos/acme/tracker/contents/docs/agent-setup/T-241.md", self.calls("gh api"))
        self.assertEqual(self.calls("tracker note"), [])

    def test_client_lane_stays_on_claude_and_build_task_lane_does_not(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241")
        self.tick()
        calls = self.calls("model-for") + self.calls("review-pr")
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertTrue(calls and all(c.endswith("MFH=claude") for c in calls), calls)
        self.state.rename(self.t / "state-old")
        (self.fake / f"status-{sha}.json").unlink()
        (self.fake / "runner").write_text("build-task")  # routine-switch decides, as in build-dispatch
        self.clear()
        self.tick()
        calls = self.calls("model-for") + self.calls("review-pr")
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertTrue(calls and all(c.endswith(" MFH=") for c in calls), calls)
        self.assertTrue(all(" MFR=" in c and " MFR= " not in c for c in calls), "the repo decides which tools may see it")

    def test_runner_comes_from_routine_switch_without_a_conf_key(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241")
        (self.fake / "runner").write_text("build-task")
        self.tick()
        calls = self.calls("model-for") + self.calls("review-pr")
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertTrue(calls and all(c.endswith(" MFH=") for c in calls), calls)
        self.assertTrue(all(" MFR=" in c and " MFR= " not in c for c in calls), "the repo decides which tools may see it")

    def test_mixed_family_with_no_common_reviewer_is_refused(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", agent="")
        (self.fake / "commits-7.json").write_text(json.dumps([
            {"commit": {"message": "a\n\nCo-Authored-By: Claude Sonnet 5.5 <n@example.invalid>"}},
            {"commit": {"message": "b\n\nCo-Authored-By: Claude Opus 5.5 <n@example.invalid>"}},
            {"commit": {"message": "c\n\nCo-Authored-By: Claude Haiku 5.5 <n@example.invalid>"}}]))
        self.tick()
        self.assertEqual(self.calls("review-pr"), [])
        self.assertIn("no reviewer model distinct", self.calls("tracker note")[0])

    def test_two_family_pr_gets_a_reviewer_every_builder_allows(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", agent="")
        (self.fake / "commits-7.json").write_text(json.dumps([
            {"commit": {"message": "a\n\nCo-Authored-By: Claude Sonnet 5.5 <n@example.invalid>"}},
            {"commit": {"message": "b\n\nCo-Authored-By: Claude Opus 5.5 <n@example.invalid>"}}]))
        self.tick()
        rev = self.calls("review-pr")
        self.assertEqual(len(rev), 1)
        # review-pr gets every builder, so its own fallbacks avoid them all
        self.assertIn("--built-by claude/sonnet-5-5,claude/opus-5-5 ", rev[0])

    # --- T-257: the reason, the 6 h retry, the claude-only fallback reviewer
    def stopped_pr(self, reason="boom stderr"):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257")
        (self.fake / "rp-fail").write_text("99")
        (self.fake / "rp-why").write_text(reason)
        self.env["PR_INTAKE_NOW"] = "1000000"
        for _ in range(3):
            self.assertEqual(self.tick().returncode, 0)
        return sha

    def test_failed_review_reason_is_in_state_and_note(self):
        self.stopped_pr("agy: quota exhausted for the day")
        notes = self.calls("tracker note")
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("agy: quota exhausted for the day", notes[0])
        st = json.loads(next(self.state.glob("proj.json")).read_text())
        rec = st["acme/code#7"][next(iter(st["acme/code#7"]))]
        self.assertEqual(rec["reason"], "agy: quota exhausted for the day")
        self.assertEqual(rec["attempts"], 3)

    def test_reason_is_cut_to_the_last_300_characters(self):
        self.stopped_pr("A" * 500 + "THE-END")
        note = self.calls("tracker note")[0]
        self.assertIn("A" * 293 + "THE-END", note)
        self.assertNotIn("A" * 294 + "THE-END", note)

    def test_exit_3_reason_is_the_json_error(self):
        (self.fake / "rp-exit3").write_text("1")
        self.stopped_pr("no usable model: all excluded")
        self.assertIn("no usable model: all excluded", self.calls("tracker note")[0])

    def test_a_check_that_began_after_the_look_uses_no_attempt(self):  # T-366
        (self.fake / "rp-exit3").write_text("ci_running")
        self.stopped_pr("no verdict yet: 1 check(s) still running")
        self.assertEqual(len(self.calls("review-pr")), 3, "asked again every tick")
        rec = next(iter(json.loads((self.state / "proj.json").read_text())["acme/code#7"].values()))
        self.assertEqual((rec.get("attempts", 0), self.calls("tracker note")), (0, []))

    def test_a_card_at_its_review_cap_is_noted_once_and_not_asked_every_tick(self):  # T-306
        (self.fake / "rp-capped").write_text("1")
        self.stopped_pr()
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertEqual(len(self.calls("tracker note")), 1)
        self.assertIn("4 failed reviews on proj T-5", self.calls("tracker note")[0])

    def test_stopped_sha_is_retried_once_per_six_hours_without_a_new_note(self):
        self.stopped_pr()
        self.assertEqual(len(self.calls("review-pr")), 3)
        self.env["PR_INTAKE_NOW"] = str(1000000 + 5 * 3600)
        self.tick()
        self.assertEqual(len(self.calls("review-pr")), 3, "not yet due at 5 h")
        self.env["PR_INTAKE_NOW"] = str(1000000 + 6 * 3600 + 1)
        self.tick(); self.tick()
        self.assertEqual(len(self.calls("review-pr")), 4, "one retry at 6 h, the second tick is inside the new window")
        self.assertEqual(len(self.calls("tracker note")), 1, "same reason, no new note")
        (self.fake / "rp-fail").write_text("3")  # the reviewer is fixed: the next retry gives a verdict
        self.env["PR_INTAKE_NOW"] = str(1000000 + 13 * 3600)
        self.tick()
        self.assertEqual(len(self.calls("review-pr")), 5)
        self.assertEqual(len(self.calls("tracker reviewed")), 1)

    def test_retry_with_a_new_reason_notes_again(self):
        self.stopped_pr("first cause")
        (self.fake / "rp-why").write_text("second cause")
        self.env["PR_INTAKE_NOW"] = str(1000000 + 7 * 3600)
        self.tick()
        notes = self.calls("tracker note")
        self.assertEqual(len(notes), 2, notes)
        self.assertIn("second cause", notes[1])

    def test_state_without_an_attempt_time_is_due(self):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257")
        self.state.mkdir()
        (self.state / "proj.json").write_text(json.dumps({"acme/code#7": {sha: {"attempts": 3, "noted": ["unusable"]}}}))
        self.tick()
        self.assertEqual(len(self.calls("review-pr")), 1)

    def test_no_reviewer_is_retried_after_six_hours_and_noted_once(self):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257", agent="claude/NOREV@vps")
        self.env["PR_INTAKE_NOW"] = "1000000"
        self.tick()
        self.clear()
        self.env["PR_INTAKE_NOW"] = str(1000000 + 3600)
        self.tick()
        self.assertEqual(self.calls("model-for"), [], "not due yet")
        self.env["PR_INTAKE_NOW"] = str(1000000 + 6 * 3600 + 1)
        self.tick()
        self.assertTrue(self.calls("model-for"), "due: asked again")
        self.assertEqual(self.calls("tracker note"), [], "same reason, no second note")
        self.row("T-257", agent="claude/sonnet-5-5@vps")  # a reviewer is possible now
        self.env["PR_INTAKE_NOW"] = str(1000000 + 13 * 3600)
        self.tick()
        self.assertEqual(len(self.calls("review-pr")), 1)

    def test_opus_built_claude_only_lane_is_reviewed_with_the_real_model_for(self):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257", agent="claude/opus-5-5@vps")
        self.env["MODEL_FOR_BIN"] = str(BIN / "model-for")  # the real routing.json: sonnet at high effort, no Gemini
        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len(self.calls("review-pr")), 1, r.stdout)
        self.assertEqual(self.calls("tracker note"), [])

    # --- T-259: only review-pr's own status counts; a card with no Doc is reviewed in card mode
    def test_hand_posted_status_is_not_a_review(self):
        sha = self.push("feat/t259-x", 7)
        self.set_prs(self.pr(7, "feat/t259-x", sha))
        self.row("T-259")
        for desc in ("", "reviewed by hand, looks fine", "review-pr pass"):
            (self.fake / f"status-{sha}.json").write_text(json.dumps({"state": "success", "statuses": [{"context": "routine/review", "state": "success", "description": desc}]}))
            shutil.rmtree(self.state, ignore_errors=True)  # a fresh sha each round
            self.clear()
            self.tick()
            self.assertEqual(len(self.calls("review-pr")), 1, desc)

    def test_row_without_a_doc_is_reviewed_in_card_mode(self):
        sha = self.push("feat/t259-x", 7)
        self.set_prs(self.pr(7, "feat/t259-x", sha))
        self.row("T-259", doc="")
        (self.fake / "headsha-7").write_text(sha)
        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        rev = self.calls("review-pr")
        self.assertEqual(len(rev), 1, rev)
        for part in ("--task T-259", "--project proj", "--pr 7", "--repo acme/code", "--post", "--built-by"):
            self.assertIn(part, rev[0])
        for part in ("--doc", "--dir", "--base"):
            self.assertNotIn(part, rev[0])
        self.assertTrue(rev[0].endswith("MFH=claude"), "a client lane stays on claude")
        self.assertEqual(self.calls("tracker note"), [])
        self.assertEqual(len(self.calls("tracker reviewed")), 1)
        self.assertEqual(len(self.calls("pr-watch")), 1)

    def test_trailer_builders_count_beside_the_agent_column(self):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257", agent="claude/opus-5-5@vps")
        (self.fake / "commits-7.json").write_text(json.dumps([{"commit": {"message": "a\n\nCo-Authored-By: Claude Sonnet 5.5 <n@example.invalid>"}}]))
        self.tick()
        self.assertIn("--built-by claude/sonnet-5-5,claude/opus-5-5@vps ", self.calls("review-pr")[0])

    def test_real_model_for_fallbacks_stay_off_every_builders_family(self):
        sha = self.push("feat/t257-x", 7)
        self.set_prs(self.pr(7, "feat/t257-x", sha))
        self.row("T-257", agent="claude/opus-5-5@vps, agy/gemini-4-neon-high@vps")
        self.env["MODEL_FOR_BIN"] = str(BIN / "model-for")
        (self.fake / "runner").write_text("build-task")
        self.tick()
        a = self.calls("review-pr")[0].split()
        mf = [str(BIN / "model-for"), "--step", "review", "--risk", "normal", "--size", "normal", "--built-by", a[a.index("--built-by") + 1]]
        env = {k: v for k, v in os.environ.items() if k not in ("MODEL_FOR_HARNESS", "AGENT_ACCOUNT_FIRST")}  # a builder's routing pin must not steer the chain
        seen, r = [], subprocess.run(mf, capture_output=True, text=True, env=env)
        while r.returncode == 0:  # walk the chain as review-pr does when a reviewer is out
            seen.append(json.loads(r.stdout)["model"])
            r = subprocess.run(mf + ["--after", seen[-1]], capture_output=True, text=True, env=env)
        self.assertEqual(seen, ["sonnet"])

    def test_pr_intake_has_no_merge_call(self):
        src = PR_INTAKE.read_text()
        self.assertNotIn("pr merge", src)
        self.assertNotIn('"merge",', src.replace('"--then", "merge"', ""))


if __name__ == "__main__":
    unittest.main()
