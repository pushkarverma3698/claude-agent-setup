#!/usr/bin/env python3
"""Tests for routines/bin/pr-intake (T-241): fake gh, review-pr, model-for, pr-watch, tracker, runs, task-doc and a real git repo.
No network, no sudo, no tokens. Usage: python3 routines/tests/test_pr_intake.py
"""
import json
import os
import subprocess
import sys
import tempfile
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
open(F + "/calls.log", "a").write("review-pr " + " ".join(a) + " MFH=" + os.environ.get("MODEL_FOR_HARNESS", "") + "\n")
d = a[a.index("--dir") + 1]
sha = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
if os.path.exists(F + "/broken"):  # no verdict: what to put on stderr / stdout, and the exit code
    b = json.load(open(F + "/broken"))
    sys.stderr.write(b.get("stderr", "")); sys.stdout.write(b.get("stdout", "")); sys.exit(b["code"])
v = open(F + "/verdict").read().strip() if os.path.exists(F + "/verdict") else "pass"
json.dump({"state": "success" if v == "pass" else "failure", "statuses": [{"context": "routine/review", "state": "success" if v == "pass" else "failure"}]}, open(F + "/status-%s.json" % sha, "w"))
print(json.dumps({"verdict": v, "sha": sha, "model": "opus-5", "harness": "claude",
                  "findings": [{"severity": "blocker", "file": "a.py", "line": 3, "problem": "boom", "scenario": "x"}] if v == "fail" else []}))
sys.exit(0 if v == "pass" else 1)
'''
MODEL_FOR = r'''#!/usr/bin/env python3
import json, os, sys
F = os.environ["FAKE"]
a = sys.argv[1:]
open(F + "/calls.log", "a").write("model-for " + " ".join(a) + " MFH=" + os.environ.get("MODEL_FOR_HARNESS", "") + "\n")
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
        self.env = dict(os.environ, FAKE=str(self.fake), PR_INTAKE_CONF_DIR=str(self.conf), PR_INTAKE_STATE_DIR=str(self.state),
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
        for part in ("--pr 7", "--repo acme/code", "--post", "--built-by", "--doc"):
            self.assertIn(part, rev[0])
        mf = self.calls("model-for")
        self.assertTrue(all("--step review" in c for c in mf), mf)
        picks = [c for c in mf if "--built-by" in c]  # the others only ask whether the paths are risky
        self.assertTrue(picks and all("--built-by claude/sonnet-5-5@vps" in c for c in picks), mf)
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
        (self.fake / f"status-{s1}.json").write_text(json.dumps({"state": "success", "statuses": [{"context": "routine/review", "state": "success"}]}))
        (self.fake / "checks.json").write_text(json.dumps({"check_runs": [{"name": "ci", "status": "completed", "conclusion": "failure"}]}))
        self.tick()
        self.assertEqual(self.calls("review-pr"), [])
        (self.fake / "checks.json").write_text(json.dumps({"check_runs": [{"name": "ci", "status": "in_progress", "conclusion": None}]}))
        self.tick()  # pending is fine: #2 is reviewed, #1 already has its status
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
        self.assertTrue(calls and all(c.endswith("MFH=") for c in calls), calls)

    def test_runner_comes_from_routine_switch_without_a_conf_key(self):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241")
        (self.fake / "runner").write_text("build-task")
        self.tick()
        calls = self.calls("model-for") + self.calls("review-pr")
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertTrue(calls and all(c.endswith("MFH=") for c in calls), calls)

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

    # --- T-257: the reason is recorded and a stopped sha is retried
    def at(self, hours):
        self.env["PR_INTAKE_NOW"] = str(1_000_000 + hours * 3600)
        self.clear()
        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

    def record(self, sha):
        return json.loads((self.state / "proj.json").read_text())["acme/code#7"][sha]

    def broken(self, **kw):
        (self.fake / "broken").write_text(json.dumps(kw))

    def one_pr(self, **kw):
        sha = self.push("feat/t241-x", 7)
        self.set_prs(self.pr(7, "feat/t241-x", sha))
        self.row("T-241", **kw)
        return sha

    def test_no_verdict_records_stderr_and_is_retried_every_6h(self):
        sha = self.one_pr()
        self.broken(code=2, stderr="HEAD-" + "x" * 400 + " review-pr: model-for failed: boom in /tmp/review-pr-abcd1234/wt\n")
        self.at(0)
        err = self.record(sha)["error"]
        self.assertEqual(len(err), 300)
        self.assertIn("model-for failed: boom", err)
        self.at(0.5)
        self.assertEqual(self.calls("tracker note"), [])
        self.at(1)
        notes = self.calls("tracker note")
        self.assertEqual(len(notes), 1)
        self.assertIn("model-for failed: boom", notes[0])
        self.assertNotIn("HEAD-", notes[0])
        self.at(6.9)
        self.assertEqual(self.calls("review-pr"), [])
        self.broken(code=2, stderr="HEAD-" + "x" * 400 + " review-pr: model-for failed: boom in /tmp/review-pr-zzzz9999/wt\n")
        self.at(7)
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertEqual(self.calls("tracker note"), [], "same reason, no new note")
        self.at(7.5)
        self.assertEqual(self.calls("review-pr"), [], "one retry per 6 h")
        self.broken(code=2, stderr="review-pr: git worktree add failed\n")
        self.at(13)
        self.assertEqual(len(self.calls("tracker note")), 1)
        self.assertIn("worktree add failed", self.calls("tracker note")[0])
        (self.fake / "broken").unlink()
        self.at(19)
        self.assertEqual(len(self.calls("review-pr")), 1)
        self.assertEqual(len(self.calls("tracker reviewed")), 1)
        self.at(30)
        self.assertEqual(self.calls("review-pr"), [], "one review per sha on success")

    def test_unusable_review_with_empty_stderr_reports_its_json_error(self):
        self.one_pr()
        self.broken(code=3, stdout=json.dumps({"verdict": "unusable", "status": "limit", "error": "usage limit reached"}))
        for h in (0, 0.5, 1):
            self.at(h)
        self.assertIn("usage limit reached", self.calls("tracker note")[0])

    def test_retry_hours_come_from_the_env(self):
        self.one_pr()
        self.env["PR_INTAKE_RETRY_HOURS"] = "2"
        self.broken(code=2, stderr="nope\n")
        for h in (0, 0.1, 0.2):
            self.at(h)
        self.at(2.1)
        self.assertEqual(self.calls("review-pr"), [])
        self.at(2.3)
        self.assertEqual(len(self.calls("review-pr")), 1)

    def test_no_reviewer_is_retried_after_6h_with_no_second_note(self):
        self.one_pr(agent="claude/NOREV@vps")
        self.at(0)
        self.assertEqual(len(self.calls("tracker note")), 1)
        self.at(5)
        self.assertEqual(self.calls("model-for"), [])
        self.at(6)
        self.assertTrue(self.calls("model-for"))
        self.assertEqual(self.calls("tracker note"), [])
        self.row("T-241")
        self.at(12)
        self.assertEqual(len(self.calls("review-pr")), 1)

    def test_trailer_builders_count_beside_the_agent_column(self):
        self.one_pr(agent="claude/opus-5-5@vps")
        (self.fake / "commits-7.json").write_text(json.dumps([{"commit": {"message": "a\n\nCo-Authored-By: Claude Sonnet 5.5 <n@example.invalid>"}}]))
        self.at(0)
        # opus alone would be reviewed by sonnet, which also built this PR: review-pr is told of both
        self.assertIn("--built-by claude/sonnet-5-5,claude/opus-5-5@vps ", self.calls("review-pr")[0])

    def test_real_model_for_opus_built_client_lane_is_reviewed(self):
        self.env["MODEL_FOR_BIN"] = str(BIN / "model-for")
        self.one_pr(agent="claude/opus-5-5@vps")
        self.at(0)
        self.assertEqual(len(self.calls("review-pr")), 1, self.calls())
        self.assertIn("--built-by claude/opus-5-5@vps", self.calls("review-pr")[0])
        self.assertEqual(self.calls("tracker note"), [])

    def test_real_model_for_fallbacks_stay_off_every_builders_family(self):
        self.env["MODEL_FOR_BIN"] = str(BIN / "model-for")
        (self.fake / "runner").write_text("build-task")
        self.one_pr(agent="claude/opus-5-5@vps, agy/gemini-4-neon-high@vps")
        self.at(0)
        a = self.calls("review-pr")[0].split()
        mf = [str(BIN / "model-for"), "--step", "review", "--risk", "normal", "--size", "normal", "--built-by", a[a.index("--built-by") + 1]]
        seen, r = [], subprocess.run(mf, capture_output=True, text=True)
        while r.returncode == 0:  # walk the chain as review-pr does when a reviewer is out
            seen.append(json.loads(r.stdout)["model"])
            r = subprocess.run(mf + ["--after", seen[-1]], capture_output=True, text=True)
        self.assertEqual(seen, ["gemini-4-hydrogen-high", "sonnet"])

    def test_varying_numbers_in_stderr_do_not_make_a_new_reason(self):
        self.one_pr()
        for i, noise in enumerate(("12:34:56 took 9.8s pid 77 req_a8Fk2", "1:02:03 took 112.35s pid 4 req_zz9")):
            self.broken(code=2, stderr="y" * 400 + f" review-pr: boom at {noise}: gave up\n")
            for h in ((0, 0.5, 1) if i == 0 else (7,)):
                self.at(h)
        self.assertEqual(self.calls("tracker note"), [])
        self.broken(code=2, stderr="review-pr: HTTP 401\n")
        self.at(13)
        self.broken(code=2, stderr="review-pr: HTTP 500\n")
        self.at(19)
        self.assertEqual(len(self.calls("tracker note")), 1, "another status code is another reason")

    def test_real_model_for_risky_paths_avoid_every_builder(self):
        self.env["MODEL_FOR_BIN"] = str(BIN / "model-for")
        (self.fake / "runner").write_text("build-task")
        self.one_pr(agent="claude/opus-5-5@vps, agy/gemini-4-neon-high@vps")
        (self.fake / "files-7.json").write_text(json.dumps([{"filename": "src/auth/x.py"}]))
        self.at(0)
        # the risky chain's opus and the fallback's neon are both builders' families: hydrogen reviews
        self.assertIn("--risk risky", self.calls("review-pr")[0])
        self.assertEqual(self.calls("tracker note"), [])

    def test_pr_intake_has_no_merge_call(self):
        src = PR_INTAKE.read_text()
        self.assertNotIn("pr merge", src)
        self.assertNotIn('"merge",', src.replace('"--then", "merge"', ""))


if __name__ == "__main__":
    unittest.main()
