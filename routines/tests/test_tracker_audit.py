#!/usr/bin/env python3
"""Tests for T-210 (structured commit history, tracker log, tracker audit, nightly timer)
and T-212 remainder (NEEDS_DOC=1 in tracker next). No network, stdlib only.
Usage: python3 routines/tests/test_tracker_audit.py
"""
import csv
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
TRACKER = os.path.join(ROOT, "routines", "bin", "tracker")

HEADER = [
    "Task ID", "Title", "Milestone", "Owner", "Status", "Depends on", "Open Qs",
    "Holder", "Environment", "Run", "Branch", "PR", "Blocker", "Next step", "Updated",
    "Type", "Priority", "Doc", "Planned by", "Agent", "Reviewed by", "Rounds", "Risk", "Notes",
]

FAKE_GH = r'''#!/usr/bin/env python3
import base64, hashlib, json, os, sys, urllib.parse
D, a = os.environ["FAKE_GH_DIR"], sys.argv[1:]
open(D + "/gh.log", "a").write(" ".join(a) + "\n")

def sha(b):
    return hashlib.sha1(b).hexdigest()

def repo_from_args(args):
    if "-R" in args:
        return args[args.index("-R") + 1]
    for x in args:
        if x.startswith("repos/"):
            parts = x.split("/")
            if len(parts) >= 3:
                return parts[1] + "/" + parts[2]
    return "acme/app"

def csv_for_url(url):
    repo = repo_from_args([url])
    slug = repo.replace("/", "__")
    cand = os.path.join(D, f"tracker__{slug}.csv")
    if os.path.exists(cand):
        return cand
    return os.path.join(D, "tracker.csv")

def contents_target(args):
    url = next((x for x in args if "/contents/" in x), "")
    path = urllib.parse.unquote(url.split("/contents/", 1)[1].split("?", 1)[0])
    repo = repo_from_args(args)
    if path.startswith("proofs/"):
        return os.path.join(D, path), "proof", repo
    if path.endswith(".csv"):
        return csv_for_url(url), "csv", repo
    slug = repo.replace("/", "__")
    cand = os.path.join(D, "tracker_docs", slug, path)
    if os.path.exists(cand):
        return cand, "doc", repo
    return os.path.join(D, "tracker_docs", path), "doc", repo

if a[:2] == ["pr", "list"]:
    repo = repo_from_args(a)
    slug = repo.replace("/", "__")
    state = a[a.index("--state") + 1] if "--state" in a else "open"
    p = os.path.join(D, f"prs__{slug}.json")
    if not os.path.exists(p):
        p = os.path.join(D, "prs.json")
    prs = json.load(open(p)) if os.path.exists(p) else []
    if state == "merged":
        prs = [x for x in prs if x.get("mergedAt") or (x.get("state") or "").upper() == "MERGED"]
    elif state == "open":
        prs = [x for x in prs if (x.get("state") or "").upper() == "OPEN"]
    elif state == "closed":
        prs = [x for x in prs if (x.get("state") or "").upper() == "CLOSED"]
    sys.stdout.write(json.dumps(prs))
elif a[0] == "api" and "PUT" in a:
    body = json.load(sys.stdin)
    target, kind, repo = contents_target(a)
    with open(os.path.join(D, "commits_written.jsonl"), "a") as cf:
        cf.write(json.dumps({"repo": repo, "is_proof": kind == "proof", "message": body.get("message", "")}) + "\n")
    if kind == "proof":
        exists = os.path.exists(target)
        if exists:
            cur = open(target, "rb").read()
            if body.get("sha") != sha(cur):
                sys.stderr.write("gh: sha does not match (HTTP 409)\n"); sys.exit(1)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        open(target, "wb").write(base64.b64decode(body["content"]))
        print(json.dumps({"content": {"sha": sha(open(target, "rb").read())}}))
    else:
        cur = open(target, "rb").read()
        if body["sha"] != sha(cur):
            sys.stderr.write("gh: sha does not match (HTTP 409)\n"); sys.exit(1)
        open(target, "wb").write(base64.b64decode(body["content"]))
        print(json.dumps({"content": {"sha": sha(open(target, "rb").read())}}))
elif a[0] == "api" and "/contents/" in " ".join(a):
    target, kind, _ = contents_target(a)
    if kind == "doc" and os.environ.get("FAKE_GH_DOC_FAIL"):
        sys.stderr.write("gh: Internal Server Error (HTTP 500)\n"); sys.exit(1)
    if not os.path.exists(target):
        sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
    raw = open(target, "rb").read()
    b64 = base64.encodebytes(raw).decode()
    print(json.dumps({"sha": sha(raw), "encoding": "base64", "content": b64}))
elif a[0] == "api" and "matching-refs" in " ".join(a):
    repo = repo_from_args(a)
    slug = repo.replace("/", "__")
    prefix = "refs/heads/" + a[-1].split("/heads/", 1)[1]
    p = os.path.join(D, f"refs__{slug}.json")
    if not os.path.exists(p):
        p = os.path.join(D, "refs.json")
    refs = json.load(open(p)) if os.path.exists(p) else []
    print(json.dumps([r for r in refs if r["ref"].startswith(prefix)]))
elif a[:2] == ["pr", "view"]:
    repo = repo_from_args(a)
    num = a[2]
    p = os.path.join(D, f"prs__{repo.replace('/', '__')}.json")
    if not os.path.exists(p):
        p = os.path.join(D, "prs.json")
    prs = json.load(open(p)) if os.path.exists(p) else []
    hit = next((x for x in prs if str(x.get("number")) == str(num)), None)
    if hit is None:
        sys.stderr.write(f"GraphQL: Could not resolve to a PullRequest with the number of {num}.\n"); sys.exit(1)
    print(json.dumps(hit))
elif a[0] == "api" and "/git/commits/" in a[-1]:
    p = os.path.join(D, "commits.json")
    commits = json.load(open(p)) if os.path.exists(p) else {}
    sha_arg = a[-1].rsplit("/", 1)[1]
    print(json.dumps({"committer": {"date": commits.get(sha_arg, "2026-12-20T00:00:00Z")}}))
else:
    sys.stderr.write("fake gh: unexpected " + " ".join(a) + "\n"); sys.exit(1)
'''

FAKE_CB = r'''#!/usr/bin/env bash
case "$1" in
  --release) git -C "$FAKE_ORIGIN" branch -qD "$3" 2>/dev/null; echo released ;;
  --resume) echo 2222222222222222222222222222222222222222 ;;
  *) git -C "$FAKE_ORIGIN" branch "$2" main && echo 1111111111111111111111111111111111111111 ;;
esac
'''

FAKE_NOTIFY = '#!/usr/bin/env bash\ncat >> "$FAKE_GH_DIR/notify.log"; echo "---" >> "$FAKE_GH_DIR/notify.log"; echo sent\n'


def sh(*cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def writef(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        f.write(text)


def readf(path):
    if not os.path.exists(path):
        return ""
    with open(path) as f:
        return f.read()


def recent(hours):
    """A commit date a few hours back, so hand commits stay inside the untracked-commit window."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")


def row(task, title="Thing", status="Not started", **kw):
    r = dict.fromkeys(HEADER, "")
    r.update({"Task ID": task, "Title": title, "Status": status, "Milestone": "M1", "Owner": "Eng", "Type": "feature", "Priority": "P2"})
    r.update(kw)
    return r


def render(rows, header=HEADER):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue()


def valid_task_doc(base, task="T-101", risk="normal"):
    return (
        f"---\n"
        f"task: {task}\n"
        f"project: proj-a\n"
        f"repo: acme/app\n"
        f"base: {base}\n"
        f"risk: {risk}\n"
        f"size: small\n"
        f"by: planner\n"
        f"---\n\n"
        f"# {task}: Thing\n\n"
        f"## Problem\n"
        f"On 2026-12-20, 3 of 10 calls failed.\n\n"
        f"## Files\n"
        f"- `f.txt`\n\n"
        f"## Done when\n"
        f"1. Real path: command returns 0 on 3 consecutive calls.\n\n"
        f"## Tests\n"
        f"- Failing first: `test_thing` fails on base.\n"
        f"- Gate: `python3 -m unittest`\n\n"
        f"## Must refuse\n"
        f"- Blank input returns exit 2.\n\n"
        f"## Must not change\n"
        f"- Existing output format stays identical.\n\n"
        f"## Decisions\n"
        f"- Keep file format plain CSV (reversible).\n\n"
        f"## Out of scope\n"
        f"- Multi-region sync.\n\n"
        f"## Output format\n"
        f"- One PR with the change and its test.\n\n"
        f"## Tools and sources\n"
        f"- The code named under Files.\n\n"
        f"## Evidence\n"
        f"- Seen on the real run.\n"
    )


class AuditSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.d = self.tmp.name
        self.fake = os.path.join(d, "fake")
        self.bin = os.path.join(d, "bin")
        self.conf_dir = os.path.join(d, "conf")
        self.cwd = os.path.join(d, "cwd")
        for p in (self.fake, self.bin, self.conf_dir, self.cwd):
            os.makedirs(p)
        for name, text in (("gh", FAKE_GH), ("claim-branch", FAKE_CB), ("notify", FAKE_NOTIFY)):
            p = os.path.join(self.bin, name)
            writef(p, text)
            os.chmod(p, 0o755)
        self.origin = os.path.join(d, "acme", "app.git")
        os.makedirs(os.path.dirname(self.origin))
        sh("git", "init", "-q", "--bare", "-b", "main", self.origin)
        self.repo = os.path.join(d, "clone-a")
        sh("git", "clone", "-q", self.origin, self.repo)
        sh("git", "config", "user.email", "t@example.invalid", cwd=self.repo)
        sh("git", "config", "user.name", "t", cwd=self.repo)
        writef(os.path.join(self.repo, "f.txt"), "hello\n")
        sh("git", "add", "f.txt", cwd=self.repo)
        sh("git", "commit", "-qm", "init", cwd=self.repo)
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=self.repo)
        self.base_sha = sh("git", "rev-parse", "HEAD", cwd=self.repo)

        self.tracker_git = os.path.join(d, "tracker-git")
        sh("git", "init", "-q", "-b", "main", self.tracker_git)
        sh("git", "config", "user.email", "tracker@example.invalid", cwd=self.tracker_git)
        sh("git", "config", "user.name", "tracker", cwd=self.tracker_git)

        self.runs_file = os.path.join(d, "runs.jsonl")
        writef(self.runs_file, "")
        self.state_file = os.path.join(d, "audit-state.json")

        self.write_conf("proj-a")
        self.env = {
            **os.environ,
            "PATH": self.bin + os.pathsep + os.environ["PATH"],
            "HOME": d,
            "FAKE_GH_DIR": self.fake,
            "FAKE_ORIGIN": self.origin,
            "TRACKER_CLAIM_BRANCH": os.path.join(self.bin, "claim-branch"),
            "TRACKER_RETRY_SCALE": "0",
            "TRACKER_CONF_DIR": self.conf_dir,
            "TRACKER_ENV": "vps",
            "TRACKER_RUN": "run12345",
            "TRACKER_AGENT": "claude/opus",
            "RUNS_FILE": self.runs_file,
            "TRACKER_AUDIT_STATE": self.state_file,
        }
        for k in ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "AGENT_OVERLAY_DIR", "TRACKER_PROJECT", "AGENT_SETUP_ENV", "TRACKER_GIT_URL"):
            self.env.pop(k, None)

    def write_conf(self, project, extra="", tracker_repo="acme/tracker", code_repo="acme/app", repo_dir=None, git_url=None):
        rd = self.repo if repo_dir is None else repo_dir
        gu = self.tracker_git if git_url is None else git_url
        body = (
            f"TRACKER_REPO={tracker_repo}\n"
            f"TRACKER_PATH=backlog.csv\n"
            f"CODE_REPO={code_repo}\n"
            f"REPO_DIR={rd}\n"
            f"WORK_BASE=main\n"
            f"NOTIFY_CMD={self.bin}/notify\n"
            + (f"TRACKER_GIT_URL={gu}\n" if gu else "")
            + extra
        )
        writef(os.path.join(self.conf_dir, f"{project}.conf"), body)

    def put_csv(self, rows, tracker_repo="acme/tracker", header=HEADER):
        slug = tracker_repo.replace("/", "__")
        writef(os.path.join(self.fake, f"tracker__{slug}.csv"), render(rows, header=header))

    def put_tracker_doc(self, rel_path, content, tracker_repo="acme/tracker", git_dir=None, commit_msg=None):
        slug = tracker_repo.replace("/", "__")
        writef(os.path.join(self.fake, "tracker_docs", slug, rel_path), content)
        if git_dir is not None:
            writef(os.path.join(git_dir, rel_path), content)
            sh("git", "add", rel_path, cwd=git_dir)
            if commit_msg:
                sh("git", "commit", "-qm", commit_msg, cwd=git_dir)

    def read_rows(self, tracker_repo="acme/tracker"):
        slug = tracker_repo.replace("/", "__")
        p = os.path.join(self.fake, f"tracker__{slug}.csv")
        return {r["Task ID"]: r for r in csv.DictReader(io.StringIO(readf(p), newline=""))}

    def commit_tracker(self, rows, msg, when_iso, git_dir=None, author="tracker", header=HEADER):
        gd = git_dir or self.tracker_git
        writef(os.path.join(gd, "backlog.csv"), render(rows, header=header))
        sh("git", "add", "backlog.csv", cwd=gd)
        env = {
            **os.environ,
            "GIT_COMMITTER_DATE": when_iso,
            "GIT_AUTHOR_DATE": when_iso,
            "GIT_AUTHOR_NAME": author,
            "GIT_COMMITTER_NAME": author,
        }
        subprocess.run(["git", "commit", "-qm", msg], cwd=gd, check=True, env=env, capture_output=True, text=True)

    def run_tracker(self, *args, env=None, conf=None):
        e = {**self.env, **(env or {})}
        cmd = [sys.executable, TRACKER, *args]
        if conf:
            cmd += ["--conf", conf]
        return subprocess.run(cmd, cwd=self.cwd, env=e, capture_output=True, text=True)

    def written_commits(self):
        raw = readf(os.path.join(self.fake, "commits_written.jsonl"))
        return [json.loads(line) for line in raw.splitlines() if line.strip()]


class TestCommitBodyAndLog(AuditSandbox):
    def test_01_mutate_writes_structured_json_body(self):
        self.put_csv([row("T-142", "Audit log", status="Not started")])
        r = self.run_tracker("set", "T-142", "--field", "Priority", "--value", "P1", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        commits = self.written_commits()
        self.assertEqual(len(commits), 1)
        msg = commits[0]["message"]
        self.assertIn("\n\n", msg, f"commit message missing body: {msg!r}")
        subject, body = msg.split("\n\n", 1)
        self.assertTrue(subject.startswith("tracker: set T-142"))
        lines = [l for l in body.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, f"expected one JSON line, got: {lines!r}")
        rec = json.loads(lines[0])
        self.assertEqual(rec["task"], "T-142")
        self.assertEqual(rec["actor"], "claude/opus@vps")
        self.assertEqual(rec["run"], "run12345")
        self.assertEqual(set(rec["fields"]), {"Priority", "Updated"})
        self.assertEqual(rec["fields"]["Priority"], {"from": "P2", "to": "P1"})
        self.assertEqual(rec["fields"]["Updated"]["from"], "")
        self.assertRegex(rec["fields"]["Updated"]["to"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z$")

    def test_02_claim_and_sync_write_structured_json_bodies(self):
        self.put_csv([
            row("T-142", "First"),
            row("T-143", "Second"),
        ])
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 10, "state": "MERGED", "mergedAt": "2026-12-20T09:00:00Z", "headRefName": "feat/t142-a", "body": "Closes T-142"},
            {"number": 11, "state": "MERGED", "mergedAt": "2026-12-20T09:05:00Z", "headRefName": "feat/t143-b", "body": "Closes T-143"},
        ]))
        r = self.run_tracker("sync", "--project", "proj-a", env={"TRACKER_AGENT": "agy/helium", "TRACKER_ENV": "mac", "TRACKER_RUN": "sync99"})
        self.assertEqual(r.returncode, 0, r.stderr)
        commits = self.written_commits()
        self.assertEqual(len(commits), 1)
        _, body = commits[0]["message"].split("\n\n", 1)
        parsed = [json.loads(l) for l in body.splitlines() if l.strip()]
        by_task = {p["task"]: p for p in parsed}
        self.assertEqual(set(by_task.keys()), {"T-142", "T-143"})
        self.assertEqual(by_task["T-142"]["actor"], "agy/helium@mac")
        self.assertEqual(by_task["T-142"]["run"], "sync99")
        self.assertEqual(by_task["T-142"]["fields"]["Status"], {"from": "Not started", "to": "Done"})
        self.assertEqual(by_task["T-143"]["fields"]["PR"], {"from": "", "to": "#11"})

    def test_02b_a_merged_part_of_with_only_its_live_check_left_frees_the_slot(self):
        held = dict(Holder="vps:r1:a1b2c3", Updated="2026-12-20T08:00:00Z")
        self.put_csv([row("T-142", "Live only", status="In review", Branch="feat/t142-a", PR="#10", **held),
                      row("T-143", "Code left", status="In review", Branch="feat/t143-b", PR="#11", **held)])
        live = "a week of ledger shows blocked-run tokens down"
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 10, "state": "MERGED", "mergedAt": "2026-12-20T09:00:00Z", "headRefName": "feat/t142-a",
             "body": f"Part of T-142\nLeft: {live}.\n\nVerify after deploy: {live}."},
            {"number": 11, "state": "MERGED", "mergedAt": "2026-12-20T09:05:00Z", "headRefName": "feat/t143-b",
             "body": f"Part of T-143\nLeft: add the export button\n\nVerify after deploy: {live}."},
        ]))
        for _ in range(2):   # the second sync must change nothing
            r = self.run_tracker("sync", "--project", "proj-a")
            self.assertEqual(r.returncode, 0, r.stderr)
        rows = {x["task"]: x for x in json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)}
        self.assertEqual((rows["T-142"]["status"], rows["T-142"]["holder"], rows["T-142"]["pr"]), ("Waiting", "", "#10"))
        self.assertEqual(rows["T-142"]["next_step"], f"verify after deploy: from 2026-12-20: {live}.")
        self.assertEqual((rows["T-143"]["status"], rows["T-143"]["next_step"]), ("In review", "add the export button"))
        self.assertEqual(len(self.written_commits()), 1)

    def test_02c_a_merged_pr_in_the_cards_own_repo_frees_the_slot(self):
        # 2026-12-29 T-118: its merged PR was in another repo, which sync never read, so the row held the one builder slot
        held = dict(Holder="vps:r1:a1b2c3", Updated="2026-12-20T08:00:00Z")
        self.put_csv([row("T-142", status="In review", Branch="feat/t142-a", PR="acme/tools#10", **held),
                      row("T-143", status="In review", Branch="feat/t143-b", PR="acme/tools#11", **held),
                      row("T-144", status="In review", Branch="feat/t144-c", PR="acme/tools#12", **held),
                      row("T-145", status="Not started")])
        live = "a week of ledger shows blocked-run tokens down"
        pr = {"state": "MERGED", "mergedAt": "2026-12-20T09:00:00Z"}
        writef(os.path.join(self.fake, "prs__acme__tools.json"), json.dumps([
            {**pr, "number": 10, "headRefName": "feat/t142-a", "body": f"Part of T-142\nCloses T-145\nLeft: {live}.\n\nVerify after deploy: {live}."},
            {**pr, "number": 11, "headRefName": "feat/t143-b", "body": "Closes T-143"},
            {"number": 12, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t144-c", "body": "Closes T-144"},
        ]))
        for _ in range(2):   # the second sync must change nothing
            r = self.run_tracker("sync", "--project", "proj-a")
            self.assertEqual(r.returncode, 0, r.stderr)
        rows = {x["task"]: x for x in json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)}
        got = {k: (v["status"], v["pr"]) for k, v in rows.items()}
        self.assertEqual(got, {"T-142": ("Waiting", "acme/tools#10"), "T-143": ("Done", "acme/tools#11"),
                               "T-144": ("In review", "acme/tools#12"), "T-145": ("Not started", "")})   # another project's T-145 stays
        self.assertEqual((rows["T-142"]["holder"], rows["T-142"]["next_step"]), ("", f"verify after deploy: from 2026-12-20: {live}."))
        self.assertEqual(len(self.written_commits()), 1)

    def test_02d_an_old_merged_pr_does_not_take_a_requeued_row_back(self):
        # 2026-12-29 T-101: requeued with new work, and the next sync put the PR merged two weeks before on it again
        self.put_csv([row("T-142", status="Building", PR="#10"), row("T-143", status="Done", PR="#11"),
                      row("T-144", status="Not started"), row("T-145", status="Not started"),
                      row("T-146", status="In review", Branch="feat/t146-e", PR="#14", Answered="2026-12-20T09:05Z")], header=HEADER + ["Answered"])
        pr = {"state": "MERGED", "mergedAt": "2026-12-20T09:00:00Z"}
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {**pr, "number": 10, "headRefName": "feat/t142-a", "body": "Part of T-142\nLeft: watch prod"},
            {**pr, "number": 11, "headRefName": "feat/t143-b", "body": "Closes T-143"},
            {**pr, "number": 12, "headRefName": "feat/t144-c", "body": "Part of T-144\nLeft: add the button"},
            {**pr, "number": 13, "headRefName": "feat/t145-d", "body": "Closes T-145"},
            {**pr, "number": 14, "headRefName": "feat/t146-e", "body": "Closes T-146"},   # its own PR: a note after the merge changes nothing
        ]))
        def run(*cmd):
            r = self.run_tracker(*cmd, "--project", "proj-a")
            self.assertEqual(r.returncode, 0, r.stderr)
        for cmd in (("requeue", "T-142", "--note", "new work"), ("reopen", "T-143", "--note", "it came back"), ("sync",)):
            run(*cmd)
        rows = {x["task"]: x["status"] for x in json.loads(self.run_tracker("list", "--json", "--project", "proj-a").stdout)}
        self.assertEqual(rows, {"T-142": "Not started", "T-143": "Not started", "T-144": "Building", "T-145": "Done", "T-146": "Done"})
        new = self.read_rows()   # the reopened card is claimed on a new branch: still not closed by its old PR
        new["T-143"].update({"Status": "Claimed", "Holder": "vps:r1:a1b2c3", "Branch": "feat/t143-new", "Updated": ago(0)})
        self.put_csv(list(new.values()), header=list(new["T-143"]))
        run("sync")
        self.assertEqual(self.read_rows()["T-143"]["Status"], "Claimed")

    def test_03_tracker_log_shows_time_actor_change_newest_last(self):
        r0 = [row("T-142", "Audit log", status="Not started"), row("T-100", "Other", status="Not started")]
        self.commit_tracker(r0, "chore: seed the task tracker (routine-new)", "2026-12-18T10:00:00Z")

        # Legacy commit without JSON body
        r1 = [row("T-142", "Audit log", status="Claimed", Holder="vps:r1:a1b2c3"), row("T-100", "Other", status="Not started")]
        self.commit_tracker(r1, "tracker: claim T-142 (vps:r1:a1b2c3)", "2026-12-19T08:00:00Z")

        # Unrelated commit touching only T-100 (must NOT appear in T-142 log)
        r2 = [row("T-142", "Audit log", status="Claimed", Holder="vps:r1:a1b2c3"), row("T-100", "Other", status="Done")]
        j_other = json.dumps({"task": "T-100", "actor": "claude/sonnet@vps", "run": "r2", "fields": {"Status": {"from": "Not started", "to": "Done"}}})
        self.commit_tracker(r2, f"tracker: done T-100 (vps:r2:112233)\n\n{j_other}", "2026-12-19T09:00:00Z")

        # Hand-edited commit on T-142
        r3 = [row("T-142", "Audit log", status="Building", Holder="vps:r1:a1b2c3", Priority="P1"), row("T-100", "Other", status="Done")]
        self.commit_tracker(r3, "quick manual tweak", "2026-12-19T12:00:00Z", author="someone")

        # Structured JSON commit on T-142
        r4 = [row("T-142", "Audit log", status="In review", Holder="vps:r1:a1b2c3", Priority="P1", PR="#55"), row("T-100", "Other", status="Done")]
        j_t142 = json.dumps({
            "task": "T-142", "actor": "agy/neon@mac", "run": "r3",
            "fields": {"Status": {"from": "Building", "to": "In review"}, "PR": {"from": "", "to": "#55"}},
        })
        self.commit_tracker(r4, f"tracker: beat T-142 (mac:r3:abcdef)\n\n{j_t142}", "2026-12-20T10:30:00Z")

        t0 = time.monotonic()
        res = self.run_tracker("log", "T-142", "--project", "proj-a")
        elapsed = time.monotonic() - t0
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertLess(elapsed, 5.0)
        lines = [l for l in res.stdout.splitlines() if l.strip()]
        self.assertGreaterEqual(len(lines), 4, res.stdout)
        # Must not contain T-100-only commit
        self.assertNotIn("claude/sonnet@vps", res.stdout)
        # Newest last
        self.assertIn("2026-12-20T10:30", lines[-1])
        self.assertIn("agy/neon@mac", lines[-1])
        self.assertIn("In review", lines[-1])
        self.assertIn("#55", lines[-1])
        # Earlier entries come before latest
        idx_legacy = next(i for i, l in enumerate(lines) if "2026-12-19T08:00" in l)
        idx_manual = next(i for i, l in enumerate(lines) if "2026-12-19T12:00" in l)
        idx_latest = len(lines) - 1
        self.assertLess(idx_legacy, idx_manual)
        self.assertLess(idx_manual, idx_latest)

        # JSON output
        rj = self.run_tracker("log", "T-142", "--json", "--project", "proj-a")
        self.assertEqual(rj.returncode, 0, rj.stderr)
        items = json.loads(rj.stdout)
        self.assertEqual(items[-1]["actor"], "agy/neon@mac")
        self.assertEqual(items[-1]["fields"]["PR"], {"from": "", "to": "#55"})
        self.assertTrue(items[-1]["by_tool"])
        manual_item = next(x for x in items if "2026-12-19T12:00" in x["time"])
        self.assertFalse(manual_item["by_tool"])
        self.assertEqual(manual_item["fields"]["Priority"], {"from": "P2", "to": "P1"})

    def test_04_tracker_log_multiline_hand_edit_and_speed_on_200_commits(self):
        # Seed with a multi-line Notes cell on T-142
        r0 = [row("T-142", "Multi", status="Not started", Notes="Line one\nLine two\nLine three")]
        self.commit_tracker(r0, "chore: seed the task tracker (routine-new)", "2026-12-10T00:00:00Z")
        # 198 unrelated structured JSON commits on T-999
        for i in range(1, 199):
            j = json.dumps({"task": "T-999", "actor": "claude/haiku@vps", "run": f"r{i}", "fields": {"Next step": {"from": str(i - 1), "to": str(i)}}})
            ts = (dt.datetime(2026, 12, 11, 0, 0, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.commit_tracker(r0 + [row("T-999", "Noise", **{"Next step": str(i)})],
                                f"tracker: beat T-999 (vps:r{i}:a1b2c3)\n\n{j}", ts)
        # Hand edit modifying only middle line of T-142's multi-line Notes without mentioning T-142 in commit msg
        r_edit = [row("T-142", "Multi", status="Not started", Notes="Line one\nLine TWO edited\nLine three"),
                  row("T-999", "Noise", **{"Next step": "198"})]
        self.commit_tracker(r_edit, "fix typo in notes", "2026-12-20T12:00:00Z", author="editor")

        t0 = time.monotonic()
        res = self.run_tracker("log", "T-142", "--json", "--project", "proj-a")
        elapsed = time.monotonic() - t0
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertLess(elapsed, 5.0, f"tracker log took {elapsed:.2f}s on 200 commits")
        items = json.loads(res.stdout)
        self.assertEqual(len(items), 2, items)
        self.assertFalse(items[-1]["by_tool"])
        self.assertIn("Line TWO edited", items[-1]["fields"]["Notes"]["to"])


class TestTrackerAudit(AuditSandbox):
    def seed_clean_fixture(self):
        # Create valid doc in tracker repo (not code repo)
        self.put_tracker_doc("docs/tasks/T-104.md", valid_task_doc(self.base_sha, "T-104"), git_dir=self.tracker_git)
        rows = [
            row("T-101", "Merged done", status="Done", PR="#1", Branch="feat/t101-done"),
            row("T-102", "Clean review", status="In review", PR="#2", Branch="feat/t102-rev", Reviewed_by="", **{"Reviewed by": "claude/neon@vps pass aaaaaaa"}),
            row("T-103", "Live build", status="Building", Holder="vps:live1111:abc123", Environment="vps", Run="live1111", Branch="feat/t103-live", Updated=ago(1)),
            row("T-104", "Ready with doc", status="Not started", Doc="docs/tasks/T-104.md"),
        ]
        # Clean git history: seed + JSON-body commit (T-104 doc committed in tracker repo)
        self.commit_tracker(rows[:1], "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        j = json.dumps({"task": "T-104", "actor": "claude/opus@vps", "run": "r1", "fields": {"Doc": {"from": "", "to": "docs/tasks/T-104.md"}}})
        self.commit_tracker(rows, f"tracker: doc T-104 (vps:r1:a1b2c3)\n\n{j}", "2026-12-20T08:00:00Z")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 1, "state": "MERGED", "mergedAt": "2026-12-19T12:00:00Z", "headRefName": "feat/t101-done", "headRefOid": "1111111000000000000000000000000000000000", "body": "Closes T-101"},
            {"number": 2, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t102-rev", "headRefOid": "aaaaaaa000000000000000000000000000000000", "body": "Closes T-102"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t102-rev", "object": {"sha": "aaaaaaa000000000000000000000000000000000"}},
            {"ref": "refs/heads/feat/t103-live", "object": {"sha": "bbbbbbb000000000000000000000000000000000"}},
        ]))
        writef(self.runs_file, json.dumps({"run": "live1111", "start": "2026-12-20T09:00:00Z", "end": None, "result": None, "routine": "proj-a", "project": "app", "tasks": ["T-103"]}) + "\n")
        return rows

    def test_01_clean_fixture_prints_0_findings_and_sends_nothing(self):
        self.seed_clean_fixture()
        r = self.run_tracker("audit", "--all", "--repair", "--file-cards", "--notify")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0 findings", r.stdout)
        self.assertEqual(readf(os.path.join(self.fake, "notify.log")), "")
        self.assertEqual(self.written_commits(), [])

        rj = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(rj.returncode, 0, rj.stderr)
        data = json.loads(rj.stdout)
        self.assertEqual(data["findings"], [])

    def test_02_every_planted_fault_class_is_found_in_batches(self):
        rows = [
            # 1. Done with an unmerged PR (OPEN)
            row("T-201", "Done unmerged", status="Done", PR="#10"),
            # 2a. In review with a closed PR
            row("T-202", "In review closed", status="In review", PR="#11", Branch="feat/t202"),
            # 2b. In review with a merged PR
            row("T-203", "In review merged", status="In review", PR="#12", Branch="feat/t203"),
            # 3a. Missing branch
            row("T-204", "Missing branch", status="Building", Branch="feat/t204-gone"),
            # 3b. Missing doc
            row("T-205", "Missing doc", status="Not started", Doc="docs/tasks/T-205-missing.md"),
            # 4. Review older than PR head
            row("T-206", "Stale review", status="In review", PR="#13", Branch="feat/t206", **{"Reviewed by": "claude/neon@vps pass aaaaaaa"}),
            # 5. Held with no live run
            row("T-207", "Dead holder", status="Building", Holder="vps:dead9999:abc123", Environment="vps", Run="dead9999", Branch="feat/t207", Updated=ago(7)),
        ]
        # 6. Commit not made by the tool
        self.commit_tracker(rows[:1], "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.commit_tracker(rows, "edited backlog by hand", recent(30), author="human")
        self.put_csv(rows)

        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 10, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t201", "headRefOid": "1010101000000000000000000000000000000000", "body": "Closes T-201"},
            {"number": 11, "state": "CLOSED", "mergedAt": None, "headRefName": "feat/t202", "headRefOid": "1111111000000000000000000000000000000000", "body": "Closes T-202"},
            {"number": 12, "state": "MERGED", "mergedAt": "2026-12-20T07:00:00Z", "headRefName": "feat/t203", "headRefOid": "1212121000000000000000000000000000000000", "body": "Closes T-203"},
            {"number": 13, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t206", "headRefOid": "bbbbbbb000000000000000000000000000000000", "body": "Closes T-206"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t202", "object": {"sha": "1111111000000000000000000000000000000000"}},
            {"ref": "refs/heads/feat/t203", "object": {"sha": "1212121000000000000000000000000000000000"}},
            {"ref": "refs/heads/feat/t206", "object": {"sha": "bbbbbbb000000000000000000000000000000000"}},
            {"ref": "refs/heads/feat/t207", "object": {"sha": "2072072000000000000000000000000000000000"}},
        ]))
        writef(self.runs_file, json.dumps({"run": "dead9999", "start": "2026-12-20T06:00:00Z", "end": "2026-12-20T07:00:00Z", "result": "failed:oom", "routine": "proj-a", "project": "app", "tasks": ["T-207"]}) + "\n")
        writef(os.path.join(self.fake, "gh.log"), "")

        r = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        kinds = {(f["kind"], f["task"]) for f in data["findings"]}
        self.assertIn(("done-unmerged-pr", "T-201"), kinds)
        self.assertIn(("in-review-closed-pr", "T-202"), kinds)
        self.assertIn(("in-review-merged-pr", "T-203"), kinds)
        self.assertIn(("missing-branch", "T-204"), kinds)
        self.assertIn(("missing-doc", "T-205"), kinds)
        self.assertIn(("stale-review", "T-206"), kinds)
        self.assertIn(("held-no-live-run", "T-207"), kinds)
        self.assertTrue(any(f["kind"] == "untracked-commit" for f in data["findings"]), data["findings"])

        # Batch GitHub reads: zero `pr view` calls, at most 1 `pr list` and 1 `matching-refs`
        gh_lines = readf(os.path.join(self.fake, "gh.log")).splitlines()
        self.assertEqual([l for l in gh_lines if l.startswith("pr view ")], [], gh_lines)
        self.assertEqual(len([l for l in gh_lines if l.startswith("pr list ")]), 1, gh_lines)
        self.assertEqual(len([l for l in gh_lines if "matching-refs" in l]), 1, gh_lines)

    def test_03_repair_never_marks_done_never_touches_live_run_and_files_at_most_one_card(self):
        rows = [
            row("T-203", "In review merged", status="In review", PR="#12", Branch="feat/t203"),
            row("T-207", "Dead holder", status="Building", Holder="vps:dead9999:abc123", Environment="vps", Run="dead9999", Branch="feat/t207", Updated=ago(7)),
            row("T-208", "Live holder missing branch", status="Building", Holder="vps:live2222:abc123", Environment="vps", Run="live2222", Branch="feat/t208-not-pushed", Updated=ago(1)),
            row("T-209", "Done unmerged", status="Done", PR="#10"),
        ]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 10, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t209", "headRefOid": "1010101000000000000000000000000000000000", "body": "Closes T-209"},
            {"number": 12, "state": "MERGED", "mergedAt": "2026-12-20T07:00:00Z", "headRefName": "feat/t203", "headRefOid": "1212121000000000000000000000000000000000", "body": "Closes T-203"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t203", "object": {"sha": "1212121000000000000000000000000000000000"}},
            {"ref": "refs/heads/feat/t207", "object": {"sha": "2072072000000000000000000000000000000000"}},
        ]))
        writef(self.runs_file, "\n".join([
            json.dumps({"run": "dead9999", "start": "2026-12-20T06:00:00Z", "end": "2026-12-20T07:00:00Z", "result": "failed:oom", "routine": "proj-a", "project": "app", "tasks": ["T-207"]}),
            json.dumps({"run": "live2222", "start": "2026-12-20T08:00:00Z", "end": None, "result": None, "routine": "proj-a", "project": "app", "tasks": ["T-208"]}),
        ]) + "\n")

        r1 = self.run_tracker("audit", "--all", "--repair", "--file-cards", "--notify", "--json")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        after = self.read_rows()

        # T-203 (In review with merged PR #12) is moved to Done by --repair (T-273)
        self.assertEqual(after["T-203"]["Status"], "Done")
        self.assertEqual([f for f in d1["remaining"] if f["kind"] == "in-review-merged-pr"], [])
        # T-207 (dead holder) was repaired: Holder/Environment/Run/Updated cleared, Status still Building
        self.assertEqual(after["T-207"]["Status"], "Building")
        self.assertEqual(after["T-207"]["Holder"], "")
        self.assertEqual(after["T-207"]["Run"], "")
        # T-208 (live run) MUST NOT be touched
        self.assertEqual(after["T-208"]["Holder"], "vps:live2222:abc123")
        self.assertEqual(after["T-208"]["Branch"], "feat/t208-not-pushed")

        # At most ONE card filed for the remaining unrepaired findings
        new_ids = set(after.keys()) - {"T-203", "T-207", "T-208", "T-209"}
        self.assertEqual(len(new_ids), 1, f"expected 1 audit card, got {new_ids}")
        self.assertIsNotNone(d1["card"])
        # Telegram got 1 message for unrepaired findings
        self.assertEqual(readf(os.path.join(self.fake, "notify.log")).count("---"), 1)

        # Running a second time while that card is open files NO second card
        r2 = self.run_tracker("audit", "--all", "--repair", "--file-cards", "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        after2 = self.read_rows()
        self.assertEqual(set(after2.keys()), set(after.keys()))

    def test_04_repair_only_fault_leaves_clean_and_sends_nothing_to_telegram(self):
        rows = [
            row("T-207", "Dead holder only", status="Building", Holder="vps:dead9999:abc123", Environment="vps", Run="dead9999", Branch="feat/t207", Updated=ago(7)),
        ]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t207", "object": {"sha": "2072072000000000000000000000000000000000"}},
        ]))
        writef(self.runs_file, json.dumps({"run": "dead9999", "start": "2026-12-20T06:00:00Z", "end": "2026-12-20T07:00:00Z", "result": "failed:oom"}) + "\n")

        r = self.run_tracker("audit", "--all", "--repair", "--file-cards", "--notify")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_rows()["T-207"]["Holder"], "")
        # All repaired, 0 remaining -> no card filed, nothing sent to Telegram
        self.assertEqual(set(self.read_rows().keys()), {"T-207"})
        self.assertEqual(readf(os.path.join(self.fake, "notify.log")), "")

    def test_05_audit_all_multi_project_agent_setup_card_forged_commit_and_claimed_repair(self):
        # Clean proj-a, dirty proj-b, and agent-setup as card target
        self.seed_clean_fixture()
        git_b = os.path.join(self.d, "tracker-git-b")
        sh("git", "init", "-q", "-b", "main", git_b)
        sh("git", "config", "user.email", "t@example.invalid", cwd=git_b)
        sh("git", "config", "user.name", "t", cwd=git_b)
        git_as = os.path.join(self.d, "tracker-git-as")
        sh("git", "init", "-q", "-b", "main", git_as)
        sh("git", "config", "user.email", "t@example.invalid", cwd=git_as)
        sh("git", "config", "user.name", "t", cwd=git_as)

        self.write_conf("proj-b", tracker_repo="acme/tracker-b", code_repo="acme/app-b", git_url=git_b)
        self.write_conf("agent-setup", tracker_repo="acme/tracker-as", code_repo="acme/setup", git_url=git_as)

        rows_b = [
            row("T-501", "Claimed no branch dead", status="Claimed", Holder="vps:dead501:abcdef", Environment="vps", Run="dead501", Updated=ago(7)),
            row("T-502", "Done missing PR", status="Done", PR="#999"),
        ]
        # Commit 1: valid JSON commit; Commit 2: 'tracker: ' commit without JSON body (hidden by T-273 prefix rule);
        # Commit 3: hand commit without 'tracker: ' prefix (caught as untracked-commit)
        j1 = json.dumps({"task": "T-501", "actor": "claude/opus@vps", "run": "r1", "fields": {"Status": {"from": "", "to": "Claimed"}}})
        self.commit_tracker(rows_b[:1], f"tracker: claim T-501 (vps:r1:a1b2c3)\n\n{j1}", "2026-12-19T10:00:00Z", git_dir=git_b)
        self.commit_tracker(rows_b, "tracker: beat T-502 (vps:r2:112233)", "2026-12-20T08:00:00Z", git_dir=git_b)
        rows_b_hand = [dict(r) for r in rows_b]
        rows_b_hand[1]["Notes"] = "manual edit"
        self.commit_tracker(rows_b_hand, "manual backlog tweak", recent(29), git_dir=git_b, author="human")
        self.put_csv(rows_b_hand, tracker_repo="acme/tracker-b")
        writef(os.path.join(self.fake, "prs__acme__app-b.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app-b.json"), "[]")

        rows_as = [row("T-1", "Existing setup task", status="Done", PR="none")]
        self.commit_tracker(rows_as, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z", git_dir=git_as)
        self.put_csv(rows_as, tracker_repo="acme/tracker-as")
        writef(os.path.join(self.fake, "prs__acme__setup.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__setup.json"), "[]")

        r = self.run_tracker("audit", "--nightly", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(set(data["projects"]), {"agent-setup", "proj-a", "proj-b"})
        # 'tracker: ' commit is never untracked-commit; non-'tracker: ' hand commit is caught
        untracked_b = [f for f in data["findings"] if f["project"] == "proj-b" and f["kind"] == "untracked-commit"]
        self.assertEqual(len(untracked_b), 1, data["findings"])
        self.assertIn("manual backlog tweak", untracked_b[0]["detail"])
        # T-501 repaired from Claimed (no branch/PR) -> Not started
        after_b = self.read_rows("acme/tracker-b")
        self.assertEqual((after_b["T-501"]["Status"], after_b["T-501"]["Holder"]), ("Not started", ""))
        # Card filed into agent-setup tracker, NOT proj-a or proj-b
        self.assertEqual(data["card"]["project"], "agent-setup")
        after_as = self.read_rows("acme/tracker-as")
        self.assertIn(data["card"]["task"], after_as)
        self.assertNotIn(data["card"]["task"], after_b)

    def test_06_lease_protects_remote_holder_until_expired(self):
        # Row held from another machine (invisible in local runs.jsonl), updated 1h ago (< 6h lease)
        rows_fresh = [
            row("T-601", "Remote session", status="Building", Holder="laptop:mac99:a1b2c3",
                Environment="laptop", Run="mac99", Branch="feat/t601", Updated=ago(1)),
        ]
        self.commit_tracker(rows_fresh, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.put_csv(rows_fresh)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t601", "object": {"sha": "6016016000000000000000000000000000000000"}},
        ]))
        writef(self.runs_file, "")

        r1 = self.run_tracker("audit", "--all", "--repair", "--json")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        self.assertEqual(d1["findings"], [], f"young remote lease should not be a finding: {d1['findings']}")
        self.assertEqual(self.read_rows()["T-601"]["Holder"], "laptop:mac99:a1b2c3")

        # Same row updated 7h ago (> 6h lease): reported AND repaired
        rows_stale = [
            row("T-601", "Remote session", status="Building", Holder="laptop:mac99:a1b2c3",
                Environment="laptop", Run="mac99", Branch="feat/t601", Updated=ago(7)),
        ]
        self.put_csv(rows_stale)
        r2 = self.run_tracker("audit", "--all", "--repair", "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertTrue(any(f["kind"] == "held-no-live-run" and f["task"] == "T-601" for f in d2["findings"]), d2)
        self.assertEqual(self.read_rows()["T-601"]["Holder"], "")

    def test_07_audit_doc_exists_only_in_tracker_repo_not_code_repo(self):
        # Put one doc ONLY in code repo (must be missing-doc), and one ONLY in tracker repo (must be clean)
        writef(os.path.join(self.repo, "docs/tasks/only-code.md"), valid_task_doc(self.base_sha, "T-701"))
        self.put_tracker_doc("docs/tasks/in-tracker.md", valid_task_doc(self.base_sha, "T-702"), git_dir=self.tracker_git)
        rows = [
            row("T-701", "Doc only in code repo", status="Not started", Doc="docs/tasks/only-code.md"),
            row("T-702", "Doc in tracker repo", status="Not started", Doc="docs/tasks/in-tracker.md"),
        ]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        doc_findings = [f["task"] for f in d["findings"] if f["kind"] == "missing-doc"]
        self.assertEqual(doc_findings, ["T-701"], d["findings"])

    def test_09_tracker_prefix_commits_never_untracked_and_hand_commits_still_found(self):
        rows = [row("T-901", "Prefix test", status="Not started", Priority="P2")]
        j = json.dumps({"task": "T-901", "actor": "claude/opus@vps", "run": "r1", "fields": {"Priority": {"from": "P2", "to": "P1"}}})
        self.commit_tracker(rows, "tracker: new project proj-a (lane)", "2026-12-18T10:00:00Z", author="Pushkar Verma")
        rows[0]["Priority"] = "P1"
        self.commit_tracker(rows, f"tracker: set T-901 Priority (vps:r1:a1b2c3)\n\n{j}", "2026-12-19T10:00:00Z", author="tracker")
        # Post-JSON commits starting with "tracker: " (no JSON body, arbitrary author) must NOT be untracked-commit
        rows.append(row("T-902", "Something new", status="Not started"))
        self.commit_tracker(rows, "tracker: add 'Something new' (MacBook:session1)", "2026-12-20T08:00:00Z", author="Pushkar Verma")
        rows[0]["Notes"] = "Note 2026-12-20: added"
        self.commit_tracker(rows, "tracker: note T-901 (MacBook:session1)", "2026-12-20T08:05:00Z", author="Pushkar Verma")
        rows[0]["Priority"] = "P0"
        self.commit_tracker(rows, "tracker: set T-901 Priority (MacBook:session1)", "2026-12-20T08:10:00Z", author="Pushkar Verma")
        # Commits without "tracker: " prefix (even if author is "tracker") MUST still be reported
        rows[0]["Notes"] = "Note 2026-12-20: manual"
        self.commit_tracker(rows, "manual csv fix", recent(28), author="tracker")
        rows[0]["Notes"] = "Note 2026-12-20: no-space"
        self.commit_tracker(rows, "tracker:no-space commit", recent(27), author="tracker")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        untracked = [f for f in d["findings"] if f["kind"] == "untracked-commit"]
        details = [f["detail"] for f in untracked]
        self.assertEqual(len(untracked), 2, details)
        self.assertTrue(any("manual csv fix" in x for x in details), details)
        self.assertTrue(any("tracker:no-space commit" in x for x in details), details)
        for hidden in ("new project", "tracker: add", "tracker: note", "tracker: set"):
            self.assertFalse(any(hidden in x for x in details), details)

    def test_09b_old_untracked_commit_is_historical_and_new_one_is_reported(self):
        def days_ago(n):
            return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [row("T-951", "Age test", status="Not started", Priority="P2")]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", days_ago(30))
        rows[0]["Notes"] = "old hand edit"
        self.commit_tracker(rows, "old hand edit", days_ago(20), author="human")
        rows[0]["Notes"] = "new hand edit"
        self.commit_tracker(rows, "new hand edit", days_ago(1), author="human")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        details = [f["detail"] for f in d["findings"] if f["kind"] == "untracked-commit"]
        self.assertEqual(len(details), 1, details)
        self.assertIn("new hand edit", details[0])
        self.assertEqual(d["historical_count"], 1, d)
        old = [f for f in d["historical"] if f["kind"] == "untracked-commit"]
        self.assertEqual(len(old), 1, d["historical"])
        self.assertIn("old hand edit", old[0]["detail"])
        self.assertTrue(old[0]["historical"])

    def test_10_shared_csv_across_two_projects_lists_each_finding_once(self):
        # Two projects mirroring real bh-client / bh-morning: same shared CSV, ROW_FILTER by Owner, different CODE_REPOs
        self.write_conf("bh-client", tracker_repo="acme/shared-tracker", code_repo="acme/bh-client", extra="ROW_FILTER=Owner=FE\n")
        self.write_conf("bh-morning", tracker_repo="acme/shared-tracker", code_repo="acme/bh-morning", extra="ROW_FILTER=Owner=BE\n")
        # Remove default proj-a conf so only shared + distinct CSV projects are audited
        os.rename(os.path.join(self.conf_dir, "proj-a.conf"), os.path.join(self.d, "proj-a.conf.bak"))
        # Add a third project with a distinct TRACKER_REPO to ensure distinct CSVs are NOT collapsed
        git_other = os.path.join(self.d, "tracker-git-other")
        sh("git", "init", "-q", "-b", "main", git_other)
        sh("git", "config", "user.email", "t@example.invalid", cwd=git_other)
        sh("git", "config", "user.name", "t", cwd=git_other)
        self.write_conf("other-proj", tracker_repo="acme/other-tracker", code_repo="acme/other-app", git_url=git_other)

        shared_rows = [
            row("T-1001", "FE merged PR", status="In review", Owner="FE", PR="#42", Branch="feat/t1001"),
            row("T-1002", "BE missing doc", status="Not started", Owner="BE", Doc="docs/tasks/missing.md"),
        ]
        self.commit_tracker(shared_rows[:1], "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.commit_tracker(shared_rows, "hand edit on shared csv", recent(26), author="human")
        self.put_csv(shared_rows, tracker_repo="acme/shared-tracker")
        writef(os.path.join(self.fake, "prs__acme__bh-client.json"), json.dumps([
            {"number": 42, "state": "MERGED", "mergedAt": "2026-12-20T07:00:00Z", "headRefName": "feat/t1001",
             "headRefOid": "4242424000000000000000000000000000000000", "body": "Closes T-1001"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__bh-client.json"), "[]")
        writef(os.path.join(self.fake, "prs__acme__bh-morning.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__bh-morning.json"), "[]")

        other_rows = [row("T-1002", "Other missing doc", status="Not started", Doc="docs/tasks/missing.md")]
        self.commit_tracker(other_rows[:1], "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z", git_dir=git_other)
        other_rows[0]["Notes"] = "hand edit"
        self.commit_tracker(other_rows, "hand edit on other csv", recent(25), git_dir=git_other, author="human")
        self.put_csv(other_rows, tracker_repo="acme/other-tracker")
        writef(os.path.join(self.fake, "prs__acme__other-app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__other-app.json"), "[]")

        r = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        findings = d["findings"]
        # Hand commit on the shared CSV must appear ONCE (not once for bh-client and once for bh-morning);
        # hand commit on other-tracker stays distinct.
        shared_commits = [f for f in findings if f["kind"] == "untracked-commit" and "hand edit on shared csv" in f["detail"]]
        other_commits = [f for f in findings if f["kind"] == "untracked-commit" and "hand edit on other csv" in f["detail"]]
        self.assertEqual(len(shared_commits), 1, findings)
        self.assertEqual(len(other_commits), 1, findings)
        # Disjoint ROW_FILTER rows stay owned by their respective projects
        self.assertEqual([f["project"] for f in findings if f["kind"] == "in-review-merged-pr" and f["task"] == "T-1001"], ["bh-client"])
        self.assertEqual(sorted(f["project"] for f in findings if f["kind"] == "missing-doc" and f["task"] == "T-1002"), ["bh-morning", "other-proj"])

        # With --repair, bh-client T-1001 moves to Done and leaves 0 in-review-merged-pr findings
        rr = self.run_tracker("audit", "--all", "--repair", "--json")
        self.assertEqual(rr.returncode, 0, rr.stderr)
        dr = json.loads(rr.stdout)
        self.assertEqual([f for f in dr["remaining"] if f["kind"] == "in-review-merged-pr"], [], dr)
        self.assertEqual(self.read_rows("acme/shared-tracker")["T-1001"]["Status"], "Done")

    def test_11_repair_moves_in_review_merged_pr_to_done_and_read_only_without_repair(self):
        rows = [
            row("T-1101", "Merged unheld", status="In review", PR="#101", Branch="feat/t1101"),
            row("T-1102", "Merged with dead holder", status="In review", PR="#102", Branch="feat/t1102",
                Holder="vps:dead1102:abc123", Environment="vps", Run="dead1102", Updated=ago(8)),
            row("T-1103", "Closed not merged", status="In review", PR="#103", Branch="feat/t1103"),
            row("T-1104", "Done unmerged", status="Done", PR="#104"),
        ]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z")
        self.put_csv(rows)
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 101, "state": "MERGED", "mergedAt": "2026-12-20T07:00:00Z", "headRefName": "feat/t1101",
             "headRefOid": "1010101000000000000000000000000000000000", "body": "Closes T-1101"},
            {"number": 102, "state": "MERGED", "mergedAt": "2026-12-20T07:05:00Z", "headRefName": "feat/t1102",
             "headRefOid": "1020102000000000000000000000000000000000", "body": "Closes T-1102"},
            {"number": 103, "state": "CLOSED", "mergedAt": None, "headRefName": "feat/t1103",
             "headRefOid": "1030103000000000000000000000000000000000", "body": "Closes T-1103"},
            {"number": 104, "state": "OPEN", "mergedAt": None, "headRefName": "feat/t1104",
             "headRefOid": "1040104000000000000000000000000000000000", "body": "Closes T-1104"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t1103", "object": {"sha": "1030103000000000000000000000000000000000"}},
        ]))

        # Read-only by default: no writes without --repair
        r0 = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r0.returncode, 0, r0.stderr)
        d0 = json.loads(r0.stdout)
        self.assertEqual(self.written_commits(), [])
        self.assertEqual(sorted(f["task"] for f in d0["remaining"] if f["kind"] == "in-review-merged-pr"), ["T-1101", "T-1102"])
        self.assertTrue(all(f["repairable"] for f in d0["remaining"] if f["kind"] == "in-review-merged-pr"))

        # With --repair: moves T-1101 and T-1102 to Done, clears holder on T-1102, leaves T-1103 and T-1104 alone
        r1 = self.run_tracker("audit", "--all", "--repair", "--json")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        after = self.read_rows()
        self.assertEqual(after["T-1101"]["Status"], "Done")
        self.assertEqual((after["T-1102"]["Status"], after["T-1102"]["Holder"], after["T-1102"]["Run"]), ("Done", "", ""))
        self.assertEqual(after["T-1103"]["Status"], "In review")
        self.assertEqual(after["T-1104"]["Status"], "Done")
        self.assertEqual([f for f in d1["remaining"] if f["kind"] == "in-review-merged-pr"], [], d1)
        self.assertEqual([f for f in d1["remaining"] if f["kind"] == "held-no-live-run"], [], d1)

        # Follow-up audit confirms 0 in-review-merged-pr findings remain
        r2 = self.run_tracker("audit", "--all", "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertEqual([f for f in d2["remaining"] if f["kind"] == "in-review-merged-pr"], [], d2)
        self.assertEqual(sorted(f["kind"] for f in d2["remaining"]), ["done-unmerged-pr", "in-review-closed-pr"])

    def test_12_repair_respects_sync_guards_for_verify_part_of_check_and_requeued(self):
        hdr = HEADER + ["Answered"]
        verify_step = "verify after deploy: on prod, 7 days after deploy, check NL share under 40%"
        part_step = "add the export button"
        rows = [
            # Live founderos-jobs T-101 pattern: Next step already holds a verify-after-deploy check
            row("T-1201", "Verify pending in Next step", status="In review", PR="#201", Branch="feat/t1201",
                **{"Next step": verify_step}),
            # PR body says Part of + Left work to build: must stay In review with Left preserved
            row("T-1202", "Part of with work left", status="In review", PR="#202", Branch="feat/t1202",
                **{"Next step": part_step}),
            # Closes with written Verify after deploy check and no proof: must NOT be closed to Done
            row("T-1203", "Check without proof", status="In review", PR="#203", Branch="feat/t1203"),
            # Closes with written Verify after deploy check AND a valid passing proof: CAN close to Done
            row("T-1204", "Check with passing proof", status="In review", PR="#204", Branch="feat/t1204"),
            # Requeued after PR merged on a different branch: new work, must NOT be closed
            row("T-1205", "Requeued after merge", status="In review", PR="#205", Branch="feat/t1205-new",
                Answered="2026-12-20T09:00Z", **{"Next step": "fresh rebuild"}),
            # Plain Closes merged PR with no check, not Part of, not requeued: IS drift, closed to Done
            row("T-1206", "Plain merged closes", status="In review", PR="#206", Branch="feat/t1206"),
        ]
        self.commit_tracker(rows, "chore: seed the task tracker (routine-new)", "2026-12-19T10:00:00Z", header=hdr)
        self.put_csv(rows, header=hdr)
        writef(os.path.join(self.fake, "proofs", "proj-a", "T-1204.jsonl"), json.dumps({
            "id": "p-aabbccdd", "at": "2026-12-20T08:00:00Z", "exit": 0, "dirty": False, "commit": None,
        }) + "\n")
        writef(os.path.join(self.fake, "prs__acme__app.json"), json.dumps([
            {"number": 201, "state": "MERGED", "mergedAt": "2026-12-20T07:00:00Z", "headRefName": "feat/t1201",
             "headRefOid": "2010000000000000000000000000000000000000", "body": "Closes T-1201"},
            {"number": 202, "state": "MERGED", "mergedAt": "2026-12-20T07:05:00Z", "headRefName": "feat/t1202",
             "headRefOid": "2020000000000000000000000000000000000000", "body": "Part of T-1202\nLeft: add the export button"},
            {"number": 203, "state": "MERGED", "mergedAt": "2026-12-20T07:10:00Z", "headRefName": "feat/t1203",
             "headRefOid": "2030000000000000000000000000000000000000", "body": "Closes T-1203\n\nVerify after deploy: check /health returns 200."},
            {"number": 204, "state": "MERGED", "mergedAt": "2026-12-20T07:15:00Z", "headRefName": "feat/t1204",
             "headRefOid": "2040000000000000000000000000000000000000", "body": "Closes T-1204\n\nVerify after deploy: check /health returns 200."},
            {"number": 205, "state": "MERGED", "mergedAt": "2026-12-20T07:20:00Z", "headRefName": "feat/t1205-old",
             "headRefOid": "2050000000000000000000000000000000000000", "body": "Closes T-1205"},
            {"number": 206, "state": "MERGED", "mergedAt": "2026-12-20T07:25:00Z", "headRefName": "feat/t1206",
             "headRefOid": "2060000000000000000000000000000000000000", "body": "Closes T-1206"},
        ]))
        writef(os.path.join(self.fake, "refs__acme__app.json"), json.dumps([
            {"ref": "refs/heads/feat/t1205-new", "object": {"sha": "2052052000000000000000000000000000000000"}},
        ]))

        r = self.run_tracker("audit", "--all", "--repair", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        # Only T-1204 (usable proof) and T-1206 (plain Closes) are drift and repaired
        self.assertEqual(sorted(f["task"] for f in d["findings"] if f["kind"] == "in-review-merged-pr"), ["T-1204", "T-1206"])
        self.assertEqual([f for f in d["remaining"] if f["kind"] == "in-review-merged-pr"], [])
        after = self.read_rows()
        self.assertEqual((after["T-1201"]["Status"], after["T-1201"]["Next step"]), ("In review", verify_step))
        self.assertEqual((after["T-1202"]["Status"], after["T-1202"]["Next step"]), ("In review", part_step))
        self.assertEqual(after["T-1203"]["Status"], "In review")
        self.assertEqual(after["T-1204"]["Status"], "Done")
        self.assertEqual((after["T-1205"]["Status"], after["T-1205"]["Next step"]), ("In review", "fresh rebuild"))
        self.assertEqual(after["T-1206"]["Status"], "Done")

    def test_08_old_done_and_cancelled_findings_summarized_and_not_filed(self):
        old_ts = ago(24 * 20)
        recent_ts = ago(24 * 2)
        rows_old_only = [
            row("T-801", "Old done 1", status="Done", PR="#81", Updated=old_ts),
            row("T-802", "Old done 2", status="Done", PR="#82", Updated=old_ts),
            row("T-803", "Old cancelled doc", status="Cancelled", Doc="docs/tasks/gone.md", Updated=ago(24 * 30)),
        ]
        self.commit_tracker(rows_old_only, "chore: seed the task tracker (routine-new)", "2026-12-01T10:00:00Z")
        self.put_csv(rows_old_only)
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r1 = self.run_tracker("audit", "--nightly")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        # Counted in one summary line, NOT filed, nothing sent to Telegram
        hist_lines = [l for l in r1.stdout.splitlines() if "14d" in l or "HISTORICAL" in l]
        self.assertEqual(len(hist_lines), 1, r1.stdout)
        self.assertIn("3", hist_lines[0])
        self.assertEqual(set(self.read_rows().keys()), {"T-801", "T-802", "T-803"})
        self.assertEqual(readf(os.path.join(self.fake, "notify.log")), "")

        # Now add 1 recent Done finding (2 days old): only that 1 is filed, old 3 stay summarized and unfiled
        rows_mixed = rows_old_only + [row("T-804", "Recent done", status="Done", PR="#84", Updated=recent_ts)]
        self.put_csv(rows_mixed)
        r2 = self.run_tracker("audit", "--nightly", "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["historical_count"], 3)
        self.assertEqual([(f["kind"], f["task"]) for f in d2["remaining"]], [("done-unmerged-pr", "T-804")])
        self.assertIsNotNone(d2["card"])
        card_row = self.read_rows()[d2["card"]["task"]]
        self.assertIn("T-804", card_row["Notes"])
        self.assertNotIn("T-801", card_row["Notes"])
        self.assertNotIn("T-802", card_row["Notes"])
        self.assertNotIn("T-803", card_row["Notes"])


class TestNeedsDocNext(AuditSandbox):
    def test_01_without_needs_doc_behaviour_is_byte_for_byte_unchanged_and_no_extra_gh_calls(self):
        self.put_csv([
            row("T-301", "Normal undocumented", status="Not started", Risk="Normal", Doc="docs/tasks/T-301.md"),
            row("T-302", "Risky undocumented", status="Not started", Risk="Risky", Doc="docs/tasks/T-302.md"),
        ])
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "gh.log"), "")

        r = self.run_tracker("next", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NEXT NEW T-301", r.stdout)
        self.assertNotIn("needs a doc", r.stdout)
        self.assertNotIn("NEEDS DOC", r.stdout)
        # Prove ZERO extra GitHub calls for docs without NEEDS_DOC=1
        gh_lines = readf(os.path.join(self.fake, "gh.log")).splitlines()
        doc_calls = [l for l in gh_lines if "docs/tasks/" in l]
        self.assertEqual(doc_calls, [], gh_lines)

        rj = self.run_tracker("next", "--json", "--project", "proj-a")
        self.assertEqual(rj.returncode, 0, rj.stderr)
        data = json.loads(rj.stdout)
        self.assertEqual(data["next"]["task"], "T-301")
        self.assertNotIn("needs_doc", data)

    def test_02_with_needs_doc_reads_from_tracker_repo_reuses_task_doc_and_caches(self):
        self.write_conf("proj-a", extra="NEEDS_DOC=1\n")
        # Docs live ONLY in TRACKER_REPO (not in self.repo code checkout)
        self.put_tracker_doc("docs/tasks/T-303-bad.md", "---\ntask: T-303\n---\n# T-303\n## Problem\nTODO\n")
        self.put_tracker_doc("docs/tasks/T-304-good.md", valid_task_doc(self.base_sha, "T-304", risk="normal"))
        # A doc placed ONLY in code repo must NOT satisfy NEEDS_DOC=1
        writef(os.path.join(self.repo, "docs/tasks/T-302-only-code.md"), valid_task_doc(self.base_sha, "T-302", risk="risky"))
        self.put_csv([
            row("T-301", "Normal missing doc", status="Not started", Risk="Normal"),
            row("T-302", "Risky doc only in code repo", status="Not started", Risk="Risky", Doc="docs/tasks/T-302-only-code.md"),
            row("T-303", "Normal failing doc", status="Not started", Risk="Normal", Doc="docs/tasks/T-303-bad.md"),
            row("T-304", "Normal valid doc", status="Not started", Risk="Normal", Doc="docs/tasks/T-304-good.md"),
            row("T-305", "Small no doc", status="Not started", Risk="Small"),
            row("T-306", "Second card same doc", status="Not started", Risk="Normal", Doc="docs/tasks/T-304-good.md"),
        ])
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "gh.log"), "")

        r = self.run_tracker("next", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NEXT NEW T-304", r.stdout)
        self.assertIn("needs a doc", r.stdout)
        for tid in ("T-301", "T-302", "T-303"):
            self.assertRegex(r.stdout, rf"NEEDS DOC {tid}.*needs a doc", r.stdout)
        # Per-run cache: T-304 and T-306 share docs/tasks/T-304-good.md -> fetched only ONCE
        gh_lines = readf(os.path.join(self.fake, "gh.log")).splitlines()
        good_calls = [l for l in gh_lines if "T-304-good.md" in l]
        self.assertEqual(len(good_calls), 1, gh_lines)

        rj = self.run_tracker("next", "--json", "--project", "proj-a")
        self.assertEqual(rj.returncode, 0, rj.stderr)
        data = json.loads(rj.stdout)
        self.assertEqual(data["next"]["task"], "T-304")
        self.assertEqual([x["task"] for x in data["new"]], ["T-304", "T-305", "T-306"])
        self.assertEqual([x["task"] for x in data["needs_doc"]], ["T-301", "T-302", "T-303"])
        for x in data["needs_doc"]:
            self.assertIn("needs a doc", x["reason"])

    def test_02b_needs_doc_github_error_reports_doc_not_read_never_missing(self):
        self.write_conf("proj-a", extra="NEEDS_DOC=1\n")
        self.put_tracker_doc("docs/tasks/T-309.md", valid_task_doc(self.base_sha, "T-309", risk="normal"))
        self.put_csv([row("T-309", "Doc unreadable", status="Not started", Risk="Normal", Doc="docs/tasks/T-309.md")])
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("next", "--project", "proj-a", env={"FAKE_GH_DOC_FAIL": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NEXT NONE", r.stdout)
        self.assertIn("doc not read", r.stdout)
        self.assertNotIn("missing", r.stdout.lower())

        rj = self.run_tracker("next", "--json", "--project", "proj-a", env={"FAKE_GH_DOC_FAIL": "1"})
        data = json.loads(rj.stdout)
        self.assertIn("doc not read", data["needs_doc"][0]["reason"])
        self.assertNotIn("missing", data["needs_doc"][0]["reason"].lower())

    def test_05_tracker_doc_sets_updated_on_change_or_touch(self):
        self.put_csv([row("T-901", "Doc touch test", status="Claimed", Holder="vps:h1:abc123", Updated="2026-12-01T10:00Z")])
        # 1. Path changes -> Updated moves, Status & Holder untouched
        r1 = self.run_tracker("doc", "T-901", "--path", "docs/t901.md", "--by", "agy/helium@vps", "--project", "proj-a")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        g1 = self.read_rows()["T-901"]
        self.assertEqual((g1["Status"], g1["Holder"]), ("Claimed", "vps:h1:abc123"))
        self.assertNotEqual(g1["Updated"], "2026-12-01T10:00Z")

        # 2. Reset Updated to old stamp; repeat same path+by WITHOUT --touch -> Updated stays old, no PUT
        self.put_csv([row("T-901", "Doc touch test", status="Claimed", Holder="vps:h1:abc123",
                          Doc="docs/t901.md", **{"Planned by": "agy/helium@vps"}, Updated="2026-12-01T10:00Z")])
        n_before = len(self.written_commits())
        r2 = self.run_tracker("doc", "T-901", "--path", "docs/t901.md", "--by", "agy/helium@vps", "--project", "proj-a")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.read_rows()["T-901"]["Updated"], "2026-12-01T10:00Z")
        self.assertEqual(len(self.written_commits()), n_before)

        # 3. Same path, planner changes -> Updated moves
        r3 = self.run_tracker("doc", "T-901", "--path", "docs/t901.md", "--by", "claude/opus@vps", "--project", "proj-a")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertNotEqual(self.read_rows()["T-901"]["Updated"], "2026-12-01T10:00Z")

        # 4. Reset Updated to old stamp; repeat same path+by WITH --touch -> Updated moves, Status & Holder untouched
        self.put_csv([row("T-901", "Doc touch test", status="Claimed", Holder="vps:h1:abc123",
                          Doc="docs/t901.md", **{"Planned by": "claude/opus@vps"}, Updated="2026-12-01T10:00Z")])
        r4 = self.run_tracker("doc", "T-901", "--path", "docs/t901.md", "--by", "claude/opus@vps", "--touch", "--project", "proj-a")
        self.assertEqual(r4.returncode, 0, r4.stderr)
        g4 = self.read_rows()["T-901"]
        self.assertEqual((g4["Status"], g4["Holder"]), ("Claimed", "vps:h1:abc123"))
        self.assertNotEqual(g4["Updated"], "2026-12-01T10:00Z")

    def test_03_with_needs_doc_small_card_is_offered_even_when_all_normal_need_docs(self):
        self.write_conf("proj-a", extra="NEEDS_DOC=1\n")
        self.put_csv([
            row("T-301", "Normal no doc", status="Not started", Risk="Normal"),
            row("T-302", "Small no doc", status="Not started", Risk="Small"),
        ])
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("next", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NEXT NEW T-302", r.stdout)
        self.assertIn("NEEDS DOC T-301", r.stdout)

    def test_04_with_needs_doc_all_undocumented_normal_yields_next_none(self):
        self.write_conf("proj-a", extra="NEEDS_DOC=1\n")
        self.put_csv([
            row("T-301", "Normal no doc", status="Not started", Risk="Normal"),
            row("T-302", "Blank risk defaults to normal", status="Not started", Risk=""),
        ])
        writef(os.path.join(self.fake, "prs__acme__app.json"), "[]")
        writef(os.path.join(self.fake, "refs__acme__app.json"), "[]")

        r = self.run_tracker("next", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NEXT NONE", r.stdout)
        self.assertIn("NEEDS DOC T-301", r.stdout)
        self.assertIn("NEEDS DOC T-302", r.stdout)


class TestSystemdAndWiring(unittest.TestCase):
    def test_systemd_units_and_installer_and_ci(self):
        svc = os.path.join(ROOT, "routines", "systemd", "tracker-audit.service")
        tmr = os.path.join(ROOT, "routines", "systemd", "tracker-audit.timer")
        self.assertTrue(os.path.isfile(svc), "missing tracker-audit.service")
        self.assertTrue(os.path.isfile(tmr), "missing tracker-audit.timer")
        svc_txt = readf(svc)
        tmr_txt = readf(tmr)
        self.assertIn("ExecStart=/usr/local/bin/tracker audit --all --repair --file-cards --notify", svc_txt)
        self.assertIn("OnCalendar=", tmr_txt)
        self.assertIn("WantedBy=timers.target", tmr_txt)
        # Public repo: no emails, tokens or user-specific paths in unit files
        for txt in (svc_txt, tmr_txt):
            self.assertIsNone(re.search(r"ghp_|github_pat_|sk-|AKIA|@gmail\.|@yahoo\.|/Users/", txt))
        # setup-claude-routines arms tracker-audit.timer
        setup_txt = readf(os.path.join(ROOT, "setup-claude-routines"))
        self.assertRegex(setup_txt, r"for t in [^\n]*\btracker-audit\b[^\n]*; do arm \"\$t\.timer\"; done")
        # CI workflow runs this test
        ci_txt = readf(os.path.join(ROOT, ".github", "workflows", "test.yml"))
        self.assertIn("routines/tests/test_tracker_audit.py", ci_txt)


if __name__ == "__main__":
    unittest.main()
