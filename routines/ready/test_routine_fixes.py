#!/usr/bin/env python3
"""Tests for the 2026-10-29 routine audit fixes: python3 -m unittest test_routine_fixes
  - claude-routine probe_verdict / probe_ok: what a one-word haiku answer means (bash 4+, GNU date: run on the VPS)
  - claude-routine rotate: the account list starts after the last run's account (round-robin, 2026-11-10)
  - claude-routine live_run: a working run with a record under 45 min old must not be stopped
  - worktree-holds --clean: a squash-merged worktree is clean; a routine worktree under work/wt/ holds nothing
  - routine-verdict: three facts per group (finished? merged + proof, needs you), idle prints idle, an all-PAUSED group is
    skipped; "Needs you" is one numbered list (PRs, founder ledger items, Blocked tracker rows; deduped, oldest first, 10 max)
    (bash 4+, GNU date, jq: run on the VPS or in CI; gh, systemctl, tracker, claude, claude-notify and the ledger are fakes)
"""
import datetime
import json
import importlib.machinery
import importlib.util
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def find(name):
    for p in (os.path.join(HERE, "..", "bin", name), shutil.which(name) or ""):
        if p and os.path.exists(p):
            return os.path.abspath(p)
    raise FileNotFoundError(name)


ROUTINE = find("claude-routine")
HOLDS = find("worktree-holds")
RWT = find("routine-worktree")
VERDICT = os.path.abspath(os.path.join(HERE, "..", "..", "routine-verdict"))


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def extract(script, *names):
    """The text of the top-level bash functions `name() {` … `^}` from the script."""
    out, grab = [], False
    for line in open(script).read().splitlines():
        if any(line.startswith(n + "() {") for n in names):
            grab = True
        if grab:
            out.append(line)
            if line == "}":
                grab = False
    return "\n".join(out)


def gnu_bash():
    r = subprocess.run(["bash", "-c", 'echo "${BASH_VERSINFO[0]}"; date -d "2026-01-01T00:00:00Z" +%s'],
                       capture_output=True, text=True)
    lines = r.stdout.split()
    return r.returncode == 0 and len(lines) == 2 and int(lines[0]) >= 4


@unittest.skipUnless(gnu_bash(), "needs bash 4+ and GNU date (the VPS)")
class ProbeAnswers(unittest.TestCase):
    def run_bash(self, body, **env):
        funcs = extract(ROUTINE, "probe_verdict", "probe_ok")
        shim = tempfile.mkdtemp()
        if not shutil.which("timeout"):
            write(os.path.join(shim, "timeout"), '#!/bin/sh\nshift\nexec "$@"\n', 0o755)
        e = dict(os.environ, PATH=shim + ":" + os.environ["PATH"], PROBE_RETRY_SLEEP="0", **env)
        try:
            return subprocess.run(["bash", "-c", "set -uo pipefail\n" + funcs + "\n" + body],
                                  capture_output=True, text=True, env=e)
        finally:
            shutil.rmtree(shim)

    def verdict(self, ans):
        r = self.run_bash('probe_verdict "$ANS"', ANS=ans)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_only_the_word_ok_is_usable(self):
        for a in ("ok", "OK.", " ok \n", "Ok"):
            self.assertEqual(self.verdict(a), "ok", repr(a))
        # 2026-10-29: "token" contains "ok", so an expired login passed
        for a in ("okay", "Okay, ok", "not ok", "OAuth token has expired"):
            self.assertNotEqual(self.verdict(a), "ok", repr(a))

    def test_auth_errors(self):
        for a in ("OAuth token has expired. Please run /login", "Invalid API key · Please run /login",
                  "API Error: 401 authentication_error",
                  # 2026-11-25: alt failed two days as "retry", so the /login alert never fired
                  "Failed to authenticate: OAuth session expired and could not be refreshed"):
            self.assertEqual(self.verdict(a), "auth", a)

    def test_limit_text_only_is_out_of_usage(self):
        for a in ("You've hit your session limit · resets 11am", "5-hour limit reached ∙ resets 3pm",
                  "Claude usage limit reached."):
            self.assertEqual(self.verdict(a), "limit", a)

    def test_empty_overloaded_and_timeout_are_not_out_of_usage(self):
        for a in ("", "\n", "API Error: 529 overloaded_error", "Request timed out"):
            self.assertEqual(self.verdict(a), "retry", repr(a))

    def probe(self, answers):
        """Run probe_ok against a fake claude that prints answers[i] on call i; returns (rc, why, calls)."""
        d = tempfile.mkdtemp()
        try:
            for i, a in enumerate(answers):
                write(os.path.join(d, f"a{i}"), a)
            fake = os.path.join(d, "claude")
            write(fake, f'#!/bin/bash\nn=$(cat {d}/n 2>/dev/null || echo 0)\necho $((n+1)) >{d}/n\n'
                        f'cat {d}/a$n 2>/dev/null\n', 0o755)
            r = self.run_bash(f'claude={fake}; probe_why=; probe_ok; rc=$?; echo "$rc $probe_why"')
            calls = int(open(os.path.join(d, "n")).read())
            rc, _, why = r.stdout.strip().partition(" ")
            return int(rc), why, calls
        finally:
            shutil.rmtree(d)

    def test_probe_ok(self):
        self.assertEqual(self.probe(["ok"]), (0, "", 1))

    def test_empty_answer_retries_once_then_succeeds(self):
        # 10:51:58 UTC 10-29: alt2 and alt answered empty right after a global OOM; both had usage left
        self.assertEqual(self.probe(["", "ok"]), (0, "", 2))

    def test_empty_twice_is_unknown_not_limit(self):
        self.assertEqual(self.probe(["", ""]), (1, "unknown", 2))

    def test_limit_and_auth_do_not_retry(self):
        self.assertEqual(self.probe(["You've hit your session limit"]), (1, "limit", 1))
        self.assertEqual(self.probe(["OAuth token has expired. Please run /login"]), (1, "auth", 1))

    def test_past_due_subscription_is_billing_and_does_not_retry(self):
        # 2026-11-09: alt2 answered this every hour; as "retry" it cost 30 s a run and the founder was never told
        msg = "Claude Code can't use your Claude subscription, usually because a payment is past due · Pay or renew"
        self.assertEqual(self.verdict(msg), "billing")
        self.assertEqual(self.probe([msg]), (1, "billing", 1))


@unittest.skipUnless(gnu_bash(), "needs bash 4+ (the VPS)")
class ProfileRotation(unittest.TestCase):
    """2026-11-10: 20 of 21 routine runs in 4 days started on alt; each run now starts after the last run's account."""
    def rotate(self, *args):
        r = subprocess.run(["bash", "-c", "set -uo pipefail\n" + extract(ROUTINE, "rotate") + '\nrotate "$@"', "x", *args],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_starts_after_the_last_account_and_wraps(self):
        self.assertEqual(self.rotate("alt", "alt", "alt2", "main"), "alt2 main alt")
        self.assertEqual(self.rotate("alt2", "alt", "alt2", "main"), "main alt alt2")
        self.assertEqual(self.rotate("main", "alt", "alt2", "main"), "alt alt2 main")
        self.assertEqual(self.rotate("alt", "alt2", "alt", "main"), "main alt2 alt")

    def test_unknown_or_no_last_keeps_the_conf_order(self):
        self.assertEqual(self.rotate("", "alt", "alt2", "main"), "alt alt2 main")
        self.assertEqual(self.rotate("main", "alt", "alt2"), "alt alt2")

    def test_wiring(self):
        with open(ROUTINE) as f:
            src = f.read()
        self.assertIn('read -ra order <<<"$(rotate "$(cat "$L/last-profile" 2>/dev/null || true)" "${plist[@]}")"', src)
        self.assertIn('for p in "${order[@]}"; do', src)
        self.assertIn('[ ${#plist[@]} -lt 2 ] || echo "$profile" >"$L/last-profile"', src)


@unittest.skipUnless(gnu_bash(), "needs bash 4+ and GNU date (the VPS)")
class LiveRunGuard(unittest.TestCase):
    def check(self, state, lead_age_min, sub_age_min=None):
        d = tempfile.mkdtemp()
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            ts = lambda m: (now - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
            write(f"{d}/state.json", '{"state": "%s"}' % state)
            write(f"{d}/t.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(lead_age_min))
            if sub_age_min is not None:
                write(f"{d}/t/subagents/a.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(sub_age_min))
            funcs = extract(ROUTINE, "newest_record", "live_run")
            r = subprocess.run(["bash", "-c", f'set -uo pipefail\n{funcs}\nlive_run {d}/state.json {d}/t.jsonl; echo $?'],
                               capture_output=True, text=True)
            return r.stdout.strip()
        finally:
            shutil.rmtree(d)

    def test_recent_record_is_live(self):
        self.assertEqual(self.check("working", 10), "0")

    def test_recent_subagent_record_is_live(self):
        self.assertEqual(self.check("working", 120, 5), "0")

    def test_old_record_is_not_live(self):
        self.assertEqual(self.check("working", 60), "1")

    def test_stopped_job_is_not_live(self):
        self.assertEqual(self.check("stopped", 1), "1")

    def test_metadata_lines_and_malformed_line_do_not_hide_live_run(self):
        d = tempfile.mkdtemp()
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            ts = lambda m: (now - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
            meta = '{"type":"custom-title","customTitle":"routine: demo"}\n'
            write(f"{d}/state.json", '{"state": "working"}')
            # 60 timestamp-less metadata lines after a 10-min-old entry exceed tail -n 50
            write(f"{d}/t.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(10) + meta * 60)
            funcs = extract(ROUTINE, "newest_record", "live_run")
            run = lambda: subprocess.run(
                ["bash", "-c", f'set -euo pipefail\n{funcs}\nrc=0; live_run {d}/state.json {d}/t.jsonl || rc=$?; echo "$rc"'],
                capture_output=True, text=True).stdout.strip()
            self.assertEqual(run(), "0", "60 metadata-only lines must not make a live run look dead")
            # A stale entry behind 60 metadata lines must still be dead
            write(f"{d}/t.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(90) + meta * 60)
            self.assertEqual(run(), "1", "a stale run behind 60 metadata-only lines must stay dead")
            # A corrupt line or older trailing timestamp must not hide a newer entry
            write(f"{d}/t.jsonl",
                  '{"type":"assistant","timestamp":"%s"}\n{not-json\n{"type":"assistant","timestamp":"%s"}\n' % (ts(10), ts(90)))
            self.assertEqual(run(), "0", "a malformed line or older trailing timestamp must not hide a live record")
            # Under set -euo pipefail, an older subagent or timestamp-less file must not abort newest_record
            write(f"{d}/t.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(20))
            write(f"{d}/t/subagents/a.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(60))
            write(f"{d}/t/subagents/b.jsonl", meta)
            write(f"{d}/t/subagents/c.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(5))
            r = subprocess.run(["bash", "-c", f'set -euo pipefail\n{funcs}\nnewest_record {d}/t.jsonl'],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            want_ep = int((now - datetime.timedelta(minutes=5)).timestamp())
            self.assertTrue(r.stdout.strip().isdigit() and abs(int(r.stdout.strip()) - want_ep) <= 2,
                            f"got {r.stdout!r}, stderr={r.stderr!r}")
        finally:
            shutil.rmtree(d)

    def test_working_run_without_transcript_timestamp_is_protected_until_stale(self):
        d = tempfile.mkdtemp()
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            ts = lambda m: (now - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
            ms = lambda m: int((now - datetime.timedelta(minutes=m)).timestamp() * 1000)
            funcs = extract(ROUTINE, "newest_record", "live_run", "slot_busy")

            def run_slot(st_path, tr_path, started=""):
                r = subprocess.run(
                    ["bash", "-c",
                     f'set -euo pipefail\n{funcs}\nrc=0; slot_busy demo alt j1 "$1" "$2" "$3" || rc=$?; echo "RC=$rc"',
                     "_", st_path, tr_path, str(started)],
                    capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"crashed under set -euo pipefail: {r.stderr}")
                return r.stdout

            # Working run with no linkScanPath / nonexistent transcript yet (e.g. "context loaded, waiting on claim guard")
            write(f"{d}/state.json", json.dumps({"state": "working", "updatedAt": ts(5),
                                                 "detail": "oplify-admin routine: context loaded, waiting on claim guard"}))
            out = run_slot(f"{d}/state.json", "")
            self.assertIn("RC=0", out)
            self.assertIn("slot skipped, demo run j1 (alt)", out)
            out = run_slot(f"{d}/state.json", f"{d}/missing.jsonl")
            self.assertIn("RC=0", out)
            # Metadata-only transcript (no timestamped record yet)
            write(f"{d}/meta.jsonl", '{"type":"custom-title","customTitle":"routine: demo"}\n')
            out = run_slot(f"{d}/state.json", f"{d}/meta.jsonl")
            self.assertIn("RC=0", out)
            # Immutable startedAt >= 45 min old must NOT be kept alive by a fresh updatedAt when no transcript record exists
            write(f"{d}/oldstart.json", json.dumps({"state": "working", "startedAt": ms(60), "updatedAt": ts(2)}))
            self.assertIn("RC=1", run_slot(f"{d}/oldstart.json", f"{d}/meta.jsonl"))
            # Stale transcript record (>= 45 min) must NEVER be masked by a fresh updatedAt or startedAt
            write(f"{d}/stale.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(60))
            write(f"{d}/fresh_st.json", json.dumps({"state": "working", "startedAt": ms(2), "updatedAt": ts(1)}))
            self.assertIn("RC=1", run_slot(f"{d}/fresh_st.json", f"{d}/stale.jsonl", ms(2)))
            # Brand-new job whose state.json does not exist yet: protected for START_GRACE (10 min), dead after
            self.assertIn("RC=0", run_slot(f"{d}/no-state.json", "", ms(2)))
            self.assertIn("RC=1", run_slot(f"{d}/no-state.json", "", ms(15)))
        finally:
            shutil.rmtree(d)

    def test_slot_guard_blocks_overlap_without_transcript_or_when_agents_misses_ledger_row(self):
        d = tempfile.mkdtemp()
        try:
            with open(ROUTINE) as fh:
                src = fh.read()
            self.assertTrue("# >>> slot_guard" in src and "# <<< slot_guard" in src, "claude-routine must expose slot_guard block")
            block = src[src.index("# >>> slot_guard"):src.index("# <<< slot_guard")]
            funcs = extract(ROUTINE, "newest_record", "live_run", "slot_busy")
            now = datetime.datetime.now(datetime.timezone.utc)
            ts = lambda m: (now - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
            ms = lambda m: int((now - datetime.timedelta(minutes=m)).timestamp() * 1000)

            write(f"{d}/profile-env", f'export CLAUDE_CONFIG_DIR="{d}/cfg-$1"\nclaude="{d}/claude"\n', 0o755)
            write(f"{d}/claude", '#!/bin/bash\ncat "$CLAUDE_CONFIG_DIR/agents.json" 2>/dev/null || exit 1\n', 0o755)
            os.makedirs(f"{d}/cfg-alt/jobs/j1", exist_ok=True)
            os.makedirs(f"{d}/cfg-main/jobs/j2", exist_ok=True)

            def run_guard(runs_file):
                script = (f'set -euo pipefail\n{funcs}\nname=oplify-admin dir="{d}" plist=(alt)\n'
                          f'export CLAUDE_PROFILE_ENV="{d}/profile-env" RUNS_FILE="{runs_file}"\n'
                          f'{block}\necho REACHED\n')
                return subprocess.run(["bash", "-c", script], capture_output=True, text=True)

            # Case A: working run has no linkScanPath yet -> slot_guard must skip and exit 0 (never reach ledger close --final)
            write(f"{d}/cfg-alt/agents.json", json.dumps([
                {"id": "j1", "kind": "background", "name": "routine: oplify-admin 2026-12-21 08:01 UTC", "startedAt": ms(5)}]))
            write(f"{d}/cfg-alt/jobs/j1/state.json", json.dumps({
                "state": "working", "updatedAt": ts(5), "detail": "oplify-admin routine: context loaded, waiting on claim guard"}))
            r = run_guard(f"{d}/empty-runs.jsonl")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("REACHED", r.stdout, r.stdout)
            self.assertIn("slot skipped, oplify-admin run j1 (alt)", r.stdout)

            # Case B: `claude agents` fails/returns empty, but runs.jsonl (with a corrupt line) has an open live run on main
            write(f"{d}/cfg-alt/agents.json", "[]")
            write(f"{d}/j2.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(10))
            write(f"{d}/cfg-main/jobs/j2/state.json", json.dumps({"state": "working", "linkScanPath": f"{d}/j2.jsonl"}))
            write(f"{d}/runs.jsonl", "not-json\n" + json.dumps({
                "run": "j2", "start": ts(15), "end": None, "result": None, "routine": "oplify-admin",
                "account": "main", "state_file": f"{d}/cfg-main/jobs/j2/state.json"}) + "\n")
            r = run_guard(f"{d}/runs.jsonl")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("REACHED", r.stdout, r.stdout)
            self.assertIn("slot skipped, oplify-admin run j2 (main)", r.stdout)

            # Case C: stale working run (60 min old) -> slot_guard allows replacement
            write(f"{d}/j2.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts(60))
            r = run_guard(f"{d}/runs.jsonl")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("REACHED", r.stdout, r.stdout)
        finally:
            shutil.rmtree(d)


class OnceToday(unittest.TestCase):
    """claude-routine once_today: a failure the hourly sweep repeats sends one Telegram a day (2026-11-07: 13 in a day)."""
    def test_first_call_per_kind_and_day_only(self):
        d = tempfile.mkdtemp()
        try:
            write(f"{d}/demo.notstarted-2000-01-01", "")
            funcs = extract(ROUTINE, "once_today")
            body = 'once_today notstarted; echo $?; once_today notstarted; echo $?; once_today auth-main; echo $?; ls "$L"'
            r = subprocess.run(["bash", "-c", f'set -uo pipefail\nL={d} name=demo\n{funcs}\n{body}'],
                               capture_output=True, text=True)
            out = r.stdout.split()
            self.assertEqual(out[:3], ["0", "1", "0"], r.stderr)
            self.assertNotIn("demo.notstarted-2000-01-01", out, "yesterday's marker is removed")
        finally:
            shutil.rmtree(d)


def load_holds():
    loader = importlib.machinery.SourceFileLoader("worktree_holds_t", HOLDS)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class WorktreeHolds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.g("init", "-q", "--bare", f"{d}/origin.git")
        self.clone = f"{d}/work/task-api"
        self.g("clone", "-q", f"{d}/origin.git", self.clone)
        write(f"{self.clone}/a.txt", "1")
        self.g("add", ".", cwd=self.clone)
        self.g("commit", "-qm", "c1", cwd=self.clone)
        self.g("push", "-q", "-u", "origin", "HEAD:main", cwd=self.clone)
        self.fakebin = f"{d}/bin"
        self.set_gh("")

    def tearDown(self):
        self.tmp.cleanup()

    def g(self, *a, cwd=None):
        r = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def set_gh(self, sha):
        write(f"{self.fakebin}/gh", f"#!/bin/sh\necho '{sha}'\n", 0o755)

    def clean(self, path):
        env = dict(os.environ, PATH=self.fakebin + ":" + os.environ["PATH"])
        return subprocess.run(["python3", HOLDS, "--clean", path], capture_output=True, text=True, env=env)

    def add_wt(self, path, branch, commit=True):
        self.g("worktree", "add", "-q", "-b", branch, path, "origin/main", cwd=self.clone)
        if commit:
            write(f"{path}/b.txt", branch)
            self.g("add", "b.txt", cwd=path)
            self.g("commit", "-qm", "work", cwd=path)

    def test_squash_merged_worktree_is_clean(self):
        # the builder pushed, the PR was squash-merged and its branch deleted: no remote ref holds the commit
        # any more, but the PR head on GitHub (what gh reports) does
        wt = f"{self.d}/work/wt/x-t1"
        self.add_wt(wt, "feat/t1-x")
        self.g("push", "-q", "origin", "feat/t1-x", cwd=wt)
        sha = self.g("rev-parse", "HEAD", cwd=wt)
        self.g("push", "-q", "origin", ":feat/t1-x", cwd=wt)
        self.g("fetch", "-q", "--prune", cwd=wt)
        self.assertEqual(self.g("rev-list", "--count", "HEAD", "--not", "--remotes", cwd=wt), "1")  # the old check
        self.set_gh(sha)
        r = self.clean(wt)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_unpushed_worktree_is_not_clean(self):
        wt = f"{self.d}/work/wt/x-t2"
        self.add_wt(wt, "feat/t2-x")
        self.set_gh("")  # no PR
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("1 commit", r.stdout)

    def test_dirty_worktree_is_not_clean_even_when_pushed(self):
        wt = f"{self.d}/work/wt/x-t3"
        self.add_wt(wt, "feat/t3-x", commit=False)
        write(f"{wt}/new.txt", "x")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_gh_failure_keeps_the_worktree(self):
        wt = f"{self.d}/work/wt/x-t4"
        self.add_wt(wt, "feat/t4-x")
        write(f"{self.fakebin}/gh", "#!/bin/sh\nexit 1\n", 0o755)
        self.assertEqual(self.clean(wt).returncode, 3)

    def test_detached_worktree_whose_commit_github_holds_is_clean(self):
        # 2026-11-06: four kept-* routine copies (1.4 GB) stayed for days: detached, their branch squash-merged and deleted,
        # so no remote branch and no PR-head lookup (detached has no branch) found the commits; GitHub still had them
        wt = f"{self.d}/work/wt/kept-x-t5"
        self.add_wt(wt, "feat/t5-x")
        sha = self.g("rev-parse", "HEAD", cwd=wt)
        self.g("push", "-q", "origin", f"{sha}:refs/pull/5/head", cwd=wt)   # what a PR leaves on GitHub
        self.g("checkout", "-q", "--detach", cwd=wt)
        self.g("branch", "-D", "feat/t5-x", cwd=self.clone)
        self.assertEqual(self.g("rev-list", "--count", "HEAD", "--not", "--remotes", cwd=wt), "1")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_detached_worktree_github_lacks_is_not_clean(self):
        wt = f"{self.d}/work/wt/kept-x-t6"
        self.add_wt(wt, "feat/t6-x")
        self.g("checkout", "-q", "--detach", cwd=wt)
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def sweep(self, path):
        if not shutil.which("timeout"):   # macOS: CI's Ubuntu has coreutils timeout
            write(f"{self.fakebin}/timeout", '#!/bin/sh\nshift; exec "$@"\n', 0o755)
        env = dict(os.environ, PATH=self.fakebin + ":" + os.environ["PATH"])
        return subprocess.run(["bash", RWT, "sweep", "0", path], capture_output=True, text=True, env=env)

    def test_sweep_keeps_a_commit_only_this_disk_has(self):
        # 2026-11-06: unsaved() fetched the SHA inside the worktree, where git exits 0 for a commit it already has,
        # so sweep and clean dropped worktrees whose commits existed nowhere else
        wt = f"{self.d}/work/wt/r-t7"
        self.add_wt(wt, "feat/t7-x")
        self.g("checkout", "-q", "--detach", cwd=wt)
        r = self.sweep(wt)
        self.assertIn("keep", r.stdout, r.stdout + r.stderr)
        self.assertTrue(os.path.isdir(wt))

    def test_sweep_removes_a_commit_github_holds_in_a_pr_ref(self):
        wt = f"{self.d}/work/wt/r-t8"
        self.add_wt(wt, "feat/t8-x")
        self.g("push", "-q", "origin", "HEAD:refs/pull/8/head", cwd=wt)
        self.g("checkout", "-q", "--detach", cwd=wt)
        r = self.sweep(wt)
        self.assertIn("removed", r.stdout, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(wt))

    def test_routine_worktree_holds_nothing_but_phone_worktree_does(self):
        # 10-29: the ready script skipped T-145 for 72 h because of a dirty routine-builder worktree under work/wt/
        mod = load_holds()
        routine = f"{self.d}/work/wt/x-push-t145"
        phone = f"{self.d}/work/task-api/.claude/worktrees/t146-y"
        self.add_wt(routine, "feat/t145-x", commit=False)
        write(f"{routine}/dirty.txt", "x")
        self.add_wt(phone, "feat/t146-y", commit=False)
        write(f"{phone}/dirty.txt", "x")
        holds = mod.worktree_holds(self.clone)
        self.assertNotIn("feat/t145-x", holds)
        self.assertIn("feat/t146-y", holds)

    def test_a_quiet_worktree_saved_to_github_holds_nothing(self):
        # T-235: a stalled run's worktrees, already snapshotted by wip-save, kept three tasks out of `next` for 15 h
        mod = load_holds()
        ent, calls = [("/w/a", "feat/t14-x")], []
        def saved(path, branch, since):
            calls.append(branch); return True
        held = lambda hours, sv: mod.worktree_holds("/r", entries=ent, state=lambda p, h: (3, 1, hours), saved=sv)
        self.assertEqual(held(5.0, saved), {})                                   # quiet 5 h and saved: free
        self.assertIn("feat/t14-x", held(5.0, lambda *a: False))                 # quiet but only on this disk: held
        self.assertIn("feat/t14-x", held(0.5, saved))                            # changed 30 min ago: a live session
        self.assertEqual(calls, ["feat/t14-x"])                                   # no network call for a live one


@unittest.skipUnless(gnu_bash() and shutil.which("jq"), "needs bash 4+, GNU date and jq (the VPS, CI)")
class VerdictThreeFacts(unittest.TestCase):
    CONF = ("VERDICT=demo\nVERDICT_AT=17:30:00\nREPO=app\nPROFILE=p1\n"
            "VERDICT_REPOS=(\"app|acme/app|main\")\nVERDICT_CHECKS=(\"acme/app|ci\")\nVERDICT_QUEUE='echo \"READY (0)\"'\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.defs, self.fake = f"{d}/defs", f"{d}/fake"
        write(f"{self.defs}/routines.env", "AUTHOR=bot\nPROJ_demo=Demo\n")
        self.iso = lambda m, now=None: ((now or datetime.datetime.now(datetime.timezone.utc)) - datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
        write(f"{self.fake}/gh", "#!/bin/sh\ncase \"$1 $2\" in\n 'pr list') cat \"$FAKE/prs.json\" ;;\n 'issue list') echo 0 ;;\n api\\ repos/*/issues/*) f=\"$FAKE/issue-$(echo \"$2\" | tr / _).json\"; [ -f \"$f\" ] || exit 1; jq -r \"$4\" \"$f\" ;;\n *) exit 1 ;;\nesac\n", 0o755)
        write(f"{self.fake}/systemctl", "#!/bin/sh\ncase \"$*\" in\n *claude-routine@demo.service*) cat \"$FAKE/service.txt\" ;;\nesac\n", 0o755)
        write(f"{self.fake}/notify", "#!/bin/sh\n[ \"$1\" = --kind ] && { echo \"$2\" >> \"$FAKE/kinds.txt\"; shift 2; }\nprintf '%s\\n----\\n' \"$1\" >> \"$FAKE/sent.txt\"\necho logged\n", 0o755)
        write(f"{self.fake}/tracker", "#!/bin/sh\necho \"$*\" >> \"$FAKE/tracker.log\"\n[ -f \"$FAKE/tracker.fail\" ] && exit 2\ncat \"$FAKE/tracker.json\"\n", 0o755)
        write(f"{self.fake}/claude", "#!/bin/sh\ncat \"$FAKE/agents.json\"\n", 0o755)
        write(f"{self.fake}/profile-env", f"claude={self.fake}/claude\nCLAUDE_CONFIG_DIR={self.fake}/cfg\n")
        os.makedirs(f"{d}/work/app")
        self.set_prs([])
        self.set_service(ok=True)
        self.set_session("done")
        write(f"{self.fake}/tracker.json", json.dumps({"next": {"kind": "NONE"}, "changes": [], "blocked": []}))

    def tearDown(self):
        self.tmp.cleanup()

    def conf(self, extra="", name="demo"):
        write(f"{self.defs}/{name}.conf", self.CONF + extra)

    def set_prs(self, prs):
        write(f"{self.fake}/prs.json", json.dumps(prs))

    def set_service(self, ok=True, minutes_ago=60):
        t = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)).strftime("%a %Y-%m-%d %H:%M:%S UTC")
        write(f"{self.fake}/service.txt", f"Result={'success' if ok else 'exit-code'}\nExecMainStatus={0 if ok else 1}\n"
              f"ExecMainExitTimestamp={t}\nActiveState={'inactive' if ok else 'failed'}\n")

    def set_session(self, state):
        started = int((datetime.datetime.now().timestamp() - 4 * 3600) * 1000)
        write(f"{self.fake}/agents.json", json.dumps([{"kind": "background", "name": "routine: demo 11-02", "state": state, "startedAt": started,
                                                       "id": "abc", "sessionId": "sess", "cwd": "/w"}]))
        write(f"{self.fake}/cfg/projects/-w/sess.jsonl",
              json.dumps({"type": "assistant", "timestamp": self.iso(30), "message": {"content": []}}) + "\n")

    def pr(self, number, title, state="MERGED", conclusion="SUCCESS"):
        run = {"__typename": "CheckRun", "name": "ci", "workflowName": "test", "status": "COMPLETED", "conclusion": conclusion,
               "startedAt": self.iso(200), "completedAt": self.iso(190)}
        review = {"__typename": "StatusContext", "context": "routine/review", "state": "SUCCESS", "startedAt": self.iso(150)}
        return {"number": number, "title": title, "url": f"https://github.com/acme/app/pull/{number}", "state": state,
                "createdAt": self.iso(300), "mergedAt": self.iso(120) if state == "MERGED" else None, "isDraft": False,
                "headRefName": f"feat/t{number}-x", "baseRefName": "main", "mergeStateStatus": "CLEAN", "headRefOid": "a" * 40,
                "body": "## What changed\nx\n## How verified\ny\n## Not verified\nz\n", "statusCheckRollup": [run, review]}

    def run_verdict(self, *args, dry=False):
        env = dict(os.environ, PATH=self.fake + ":" + os.environ["PATH"], FAKE=self.fake, ROUTINE_VERDICT_DEFS=self.defs,
                   ROUTINE_VERDICT_STATE=f"{self.d}/state", ROUTINE_VERDICT_NOTIFY=f"{self.fake}/notify",
                   ROUTINE_VERDICT_TRACKER=f"{self.fake}/tracker", ROUTINE_VERDICT_WORK=f"{self.d}/work",
                   ROUTINE_VERDICT_PROFILE_ENV=f"{self.fake}/profile-env", ROUTINE_VERDICT_LEDGER=f"{self.d}/ledger.md",
                   ROUTINE_VERDICT_RUNS=f"{self.d}/runs.jsonl")
        if dry:
            env["DRY_RUN"] = "1"
        r = subprocess.run([VERDICT, *args], capture_output=True, text=True, env=env)
        sent = f"{self.fake}/sent.txt"
        return r, (open(sent).read() if os.path.exists(sent) else "")

    def day(self, ago):
        return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=ago)).strftime("%Y-%m-%d")

    def ledger(self, *items):
        """items are (days_ago, project, ref, what) open items; a string is written as given (e.g. a done item)."""
        lines = [i if isinstance(i, str) else f"- [ ] {self.day(i[0])} | {i[1]} | {i[2]} | {i[3]} | 1. do it 2. reply | agent carries on"
                 for i in items]
        write(f"{self.d}/ledger.md", "# Founder actions\n\nFormat and rules: elsewhere.\n\n" + "\n".join(lines) + "\n")

    def needs(self, sent):
        """The 'Needs you' part of the first message sent."""
        return sent.split("\n----")[0].partition("3. Needs you")[2]

    def blocked(self, *rows):
        write(f"{self.fake}/tracker.json", json.dumps({"next": {"kind": "NONE"}, "changes": [], "blocked": [
            {"task": t, "title": ti, "status": "Blocked", "pr": pr, "blocker": b, "updated": ""} for t, ti, pr, b in rows]}))

    def test_finished_merged_and_blocked(self):
        self.conf("TRACKER_REPO=acme/tracker\nVERDICT_NOTE='Tests green and merged, not deployed.'\n")
        self.set_prs([self.pr(7, "feat: add widget")])
        write(f"{self.fake}/tracker.json", json.dumps({"next": {"kind": "NONE"}, "changes": [], "blocked": [
            {"task": "T-002", "title": "Pick a provider", "status": "Blocked", "blocker": "needs founder: choose a provider"}]}))
        r, sent = self.run_verdict()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(sent, r"1\. Finished: yes, ended \d\d:\d\d UTC")
        self.assertIn("2. Merged: 1", sent)
        self.assertIn("add widget: ci success", sent)  # the "feat:" prefix is dropped
        self.assertIn("ci success", sent)
        self.assertIn("https://github.com/acme/app/pull/7", sent)
        self.assertIn("Tests green and merged, not deployed.", sent)
        self.assertIn("3. Needs you: 1", sent)
        self.assertIn("T-002", sent)
        self.assertIn("choose a provider", sent)
        self.assertNotRegex(sent, r"\bNO\b")
        self.assertIn("next --json", open(f"{self.fake}/tracker.log").read())
        self.assertIn("--conf", open(f"{self.fake}/tracker.log").read())

    def test_queue_defaults_to_the_routines_tracker_rows(self):
        """2026-11-27: no VERDICT_QUEUE counts `tracker next` new + leftover rows, never agent:* issue labels."""
        write(f"{self.defs}/demo.conf", self.CONF.replace("VERDICT_QUEUE='echo \"READY (0)\"'\n", ""))
        write(f"{self.fake}/tracker.json", json.dumps({"next": {"kind": "NEW"}, "new": [{"task": "T-1"}, {"task": "T-2"}],
                                                      "leftover": [{"task": "T-3"}], "changes": [], "blocked": []}))
        r, sent = self.run_verdict()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("although 3 tasks waiting", sent)
        self.assertIn(f"--conf {self.defs}/demo.conf", open(f"{self.fake}/tracker.log").read())

    def test_idle_group_prints_one_idle_line(self):
        self.conf()
        self.set_service(ok=True, minutes_ago=60 * 40)  # last run is older than the window
        r, sent = self.run_verdict()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        body = sent.split("\n----")[0].strip()
        self.assertEqual(len(body.splitlines()), 1, body)
        self.assertIn("idle", body.lower())
        self.assertNotRegex(body, r"\bNO\b")

    def test_all_paused_group_is_skipped(self):
        self.conf("PAUSED=1\n")
        r, sent = self.run_verdict()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sent, "")
        self.assertIn("paused", r.stdout + r.stderr)
        self.assertFalse(os.path.exists(f"{self.d}/state/demo"))

    def test_note_is_absent_without_the_field_or_without_merges(self):
        self.conf()
        self.set_prs([self.pr(7, "feat: add widget")])
        _, sent = self.run_verdict()
        self.assertIn("2. Merged: 1", sent)
        self.assertNotIn("not deployed", sent)

    def test_crashed_run_says_not_finished_and_asks_for_help(self):
        self.conf()
        self.set_service(ok=False)
        _, sent = self.run_verdict()
        self.assertRegex(sent, r"1\. Finished: no")
        self.assertNotIn("Finished: yes", sent)
        self.assertRegex(sent, r"3\. Needs you: [1-9]")

    def test_stopped_session_is_paused_not_dead(self):
        self.conf()
        self.set_session("blocked")
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, paused on the Claude usage limit", sent)

    def blocked_with_report(self, text):
        self.set_session("blocked")
        tr = f"{self.fake}/cfg/projects/-w/report.jsonl"
        write(tr, json.dumps({"type": "assistant", "isSidechain": False, "timestamp": self.iso(30),
                              "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
        write(f"{self.fake}/cfg/jobs/abc/state.json", json.dumps({"linkScanPath": tr}))

    def test_blocked_session_that_sent_its_report_finished(self):
        # 2026-11-27: runs end with "Outstanding from your end" and a Verdict line, not "Needs you: <n>",
        # and every finished run was reported as paused on the usage limit.
        for text in ("Needs you: 2", "Merged two fixes.\n\nOutstanding from your end:\n1. Open the PR.\n\nVerdict: YES",
                     "Nothing outstanding from your end.\n\nVerdict: NO: CI red, checked with gh pr checks 5"):
            with self.subTest(text=text[:20]):
                self.conf()
                self.blocked_with_report(text)
                _, sent = self.run_verdict()
                self.assertIn("1. Finished: yes", sent)
                os.remove(f"{self.fake}/sent.txt")

    def test_blocked_session_without_a_report_is_paused(self):
        self.conf()
        self.blocked_with_report("Picking T-12 now; Verdict line comes at the end.")
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, paused on the Claude usage limit", sent)

    def runs(self, *rows):
        """Run-ledger lines (T-91): each row is (start_min_ago, end_min_ago or None, result)."""
        now = datetime.datetime.now(datetime.timezone.utc)  # one clock read: every row shares it (T-124)
        write(f"{self.d}/runs.jsonl", "".join(json.dumps(
            {"run": f"r{i}", "routine": "demo", "start": self.iso(s, now), "end": self.iso(e, now) if e is not None else None,
             "result": res}) + "\n" for i, (s, e, res) in enumerate(rows)) + "not json\n")

    def test_ledger_ended_run_is_finished_whatever_the_session_state(self):
        # T-35: a run whose ledger line has ended reads as finished, though its session sits idle or blocked
        for state, result in (("idle", "idle"), ("blocked", "blocked:needs-you"), ("waiting", "merged"), ("working", "done")):
            with self.subTest(state=state):
                self.conf()
                self.set_session(state)
                self.runs((300, 280, "merged"), (90, 40, result))
                _, sent = self.run_verdict()
                # Read the end time back from the ledger line: recomputing now() fails when the minute ticks mid-test (T-182).
                with open(f"{self.d}/runs.jsonl") as f:
                    end = json.loads(f.readlines()[1])["end"][11:16] + " UTC"
                self.assertIn(f"1. Finished: yes, ended {end}, took 0h 50m.", sent)
                os.remove(f"{self.fake}/sent.txt")

    def test_nothing_built_runs_are_counted_in_one_line(self):
        # T-115: idle runs send no Telegram of their own; the verdict says how many there were
        self.conf()
        self.set_session("done")
        self.runs((300, 290, "idle"), (200, 190, "idle"), (90, 40, "merged"))
        _, sent = self.run_verdict()
        self.assertIn("2 runs, nothing built: demo", sent)

    def test_no_nothing_built_line_when_every_run_built_something(self):
        self.conf()
        self.set_session("done")
        self.runs((90, 40, "merged"))
        _, sent = self.run_verdict()
        self.assertNotIn("nothing built", sent)

    def test_ledger_open_run_falls_back_to_the_session(self):
        self.conf()
        self.set_session("working")
        self.runs((90, None, None))
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, it is still working", sent)

    def test_ledger_failed_run_says_why_and_asks_for_help(self):
        self.conf()
        self.set_session("done")
        self.set_prs([self.pr(7, "feat: add widget")])
        self.runs((90, 40, "failed:oom"))
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, it failed (oom).", sent)
        self.assertIn("did not run (it failed (oom))", sent)

    def test_ledger_limit_is_paused(self):
        self.conf()
        self.set_session("done")
        self.runs((90, 40, "blocked:limit"))
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, paused on the Claude usage limit", sent)

    def test_ledger_line_older_than_the_window_is_ignored(self):
        self.conf()
        self.set_session("blocked")
        self.runs((40 * 60, 39 * 60, "merged"))
        _, sent = self.run_verdict()
        self.assertIn("1. Finished: no, paused on the Claude usage limit", sent)

    def test_merged_pr_proof_ignores_checks_that_started_at_or_after_the_merge(self):
        # T-47 (2026-12-04): the merge itself started a CI run; its failure (or cancel) was printed as the proof
        self.conf()
        p = self.pr(7, "feat: add widget")
        merged = p["mergedAt"]
        after = lambda m: (datetime.datetime.strptime(merged, "%Y-%m-%dT%H:%M:%SZ") + datetime.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
        p["statusCheckRollup"] += [
            {"__typename": "CheckRun", "name": "ci", "workflowName": "test", "status": "COMPLETED", "conclusion": "FAILURE",
             "startedAt": after(1), "completedAt": after(3)},
            {"__typename": "CheckRun", "name": "lint", "workflowName": "test", "status": "COMPLETED", "conclusion": "SUCCESS",
             "startedAt": self.iso(200), "completedAt": self.iso(195)},
            {"__typename": "CheckRun", "name": "lint", "workflowName": "test", "status": "COMPLETED", "conclusion": "CANCELLED",
             "startedAt": merged, "completedAt": after(1)}]
        self.set_prs([p])
        _, sent = self.run_verdict()
        self.assertIn("add widget: ci success", sent)
        self.assertNotIn("failure", sent)
        self.assertNotIn("cancelled", sent)

    def test_unreadable_tracker_is_a_needs_you_item_not_silence(self):
        self.conf("TRACKER_REPO=acme/tracker\n")
        write(f"{self.fake}/tracker.fail", "")
        _, sent = self.run_verdict()
        self.assertRegex(sent, r"3\. Needs you: [1-9]")
        self.assertIn("tracker", sent.lower())

    def test_ledger_items_are_listed_for_their_own_group_only(self):
        self.conf()
        write(f"{self.defs}/other.conf", self.CONF.replace("VERDICT=demo", "VERDICT=other"))
        write(f"{self.defs}/routines.env", "AUTHOR=bot\nPROJ_demo=Demo\nPROJ_other=\"Other Co\"\n")
        self.ledger((14, "demo", "https://github.com/acme/app/issues/3", "Pick the demo provider"),
                    (3, "other-co", "https://github.com/acme/other/issues/9", "Sign the other contract"))
        _, sent = self.run_verdict("demo")
        self.assertIn("3. Needs you: 1.", sent)
        self.assertIn("1) Pick the demo provider (14d) https://github.com/acme/app/issues/3", sent)
        self.assertNotIn("other contract", sent)
        os.remove(f"{self.fake}/sent.txt")
        _, sent = self.run_verdict("other")  # "Other Co" in routines.env matches the ledger's other-co: case and punctuation do not count
        self.assertIn("1) Sign the other contract (3d) https://github.com/acme/other/issues/9", sent)
        self.assertNotIn("demo provider", sent)

    def test_ledger_project_in_the_conf_wins_over_the_display_name(self):
        self.conf("LEDGER_PROJECT=acme-shop\n")
        self.ledger((2, "acme-shop", "app#1", "Approve the shop copy"), (2, "demo", "app#2", "Not mine"))
        _, sent = self.run_verdict()
        self.assertIn("1) Approve the shop copy (2d)", sent)
        self.assertNotIn("Not mine", sent)

    def test_done_ledger_items_are_skipped(self):
        self.conf()
        self.ledger(f"- [x] {self.day(9)} | demo | app#4 | (done by agent) Old ask | 1. x | y", (5, "demo", "app#5", "Open ask"),
                    f"- [X] {self.day(9)} | demo | app#6 | Capital X is not an open item | 1. x | y")
        _, sent = self.run_verdict()
        self.assertIn("3. Needs you: 1.", sent)
        self.assertIn("1) Open ask (5d)", sent)
        self.assertNotIn("Old ask", sent)
        self.assertNotIn("Capital X", sent)

    def set_issue(self, repo, n, **fields):
        write(f"{self.fake}/issue-repos_{repo.replace('/', '_')}_issues_{n}.json", json.dumps(fields))

    def test_ledger_item_whose_issue_is_closed_is_not_listed(self):
        """T-203: a closed issue ends the ask; a merged PR, an open issue and a GitHub that does not answer keep it."""
        self.conf("CODE_REPO=acme/app\n")
        self.set_issue("acme/app", 39, state="closed")
        self.set_issue("acme/app", 40, state="closed")
        self.set_issue("acme/web", 41, state="closed")
        self.set_issue("acme/app", 48, state="open")
        self.set_issue("acme/app", 95, state="closed", pull_request={"merged_at": "2026-11-02T08:47:03Z"})
        self.ledger((50, "Demo", "app#39", "Decide on the test app"), (49, "Demo", "#40", "Bare number"),
                    (48, "Demo", "https://github.com/acme/web/issues/41", "By URL"), (47, "Demo", "app#48", "Turn on backups"),
                    (46, "Demo", "app#95", "When do we switch it on"), (45, "Demo", "app#77", "GitHub is silent"),
                    (44, "Demo", "other#39", "Unknown tag"), (43, "Demo", "AWS console", "Not a GitHub ref"))
        r, sent = self.run_verdict("demo")
        needs = self.needs(sent)
        for gone in ("Decide on the test app", "Bare number", "By URL"):
            self.assertNotIn(gone, needs)
        for kept in ("Turn on backups", "When do we switch it on", "GitHub is silent", "Unknown tag", "Not a GitHub ref"):
            self.assertIn(kept, needs)
        self.assertTrue(needs.startswith(": 5"), needs)
        self.assertIn("app#39", r.stderr)

    def test_ledger_tag_resolves_across_sibling_groups_not_unrelated_ones(self):
        """T-203 (2026-12-22): oplify-admin lists Oplify items with ref api#39 whose tag lives in another Oplify group's VERDICT_REPOS."""
        base = "VERDICT_AT=14:00:00\nREPO=app\nPROFILE=p1\nVERDICT_CHECKS=()\nVERDICT_QUEUE='echo \"READY (0)\"'\n"
        write(f"{self.defs}/routines.env", "AUTHOR=bot\nPROJ_admin=Demo\nPROJ_api=Demo\nPROJ_other=Other\n")
        write(f"{self.defs}/admin.conf", base + "VERDICT=admin\nTRACKER_REPO=acme/tracker\nCODE_REPO=acme/admin\n"
              "VERDICT_REPOS=(\"admin|acme/admin|main\")\n")
        write(f"{self.defs}/api.conf", base + "VERDICT=api\nCODE_REPO=acme/api\n"
              "VERDICT_REPOS=(\"api|acme/api|beta\")\n")
        write(f"{self.defs}/sib.conf", base + "VERDICT=sib\nLEDGER_PROJECT=DemoSibling\nTRACKER_REPO=acme/tracker\n"
              "VERDICT_REPOS=(\"svc|acme/svc|main\" \"admin|acme/wrong-admin|main\")\n")
        write(f"{self.defs}/dupproj.conf", base + "VERDICT=dupproj\nLEDGER_PROJECT=Demo\n"
              "VERDICT_REPOS=(\"amb|acme/amb1|main\" \"same|acme/same|main\")\n")
        write(f"{self.defs}/dupproj2.conf", base + "VERDICT=dupproj2\nLEDGER_PROJECT=Demo\n"
              "VERDICT_REPOS=(\"amb|acme/amb2|main\" \"same|acme/same|beta\")\n")
        write(f"{self.defs}/other.conf", base + "VERDICT=other\nTRACKER_REPO=other/tracker\n"
              "VERDICT_REPOS=(\"api|other/api|main\" \"unrel|other/unrel|main\")\n")
        # Same-project api#39 is closed while unrelated other/api#39 is open; closed unrel/repo#5 must not hide Demo's ask.
        self.set_issue("acme/admin", 1, state="open")
        self.set_issue("acme/wrong-admin", 1, state="closed")
        self.set_issue("acme/api", 39, state="closed")
        self.set_issue("other/api", 39, state="open")
        self.set_issue("acme/api", 48, state="open")
        self.set_issue("acme/api", 95, state="closed", pull_request={"merged_at": "2026-11-02T08:47:03Z"})
        self.set_issue("acme/svc", 12, state="closed")
        self.set_issue("acme/same", 14, state="closed")
        self.set_issue("acme/amb1", 7, state="closed")
        self.set_issue("acme/amb2", 7, state="closed")
        self.set_issue("other/unrel", 5, state="closed")
        self.ledger((56, "Demo", "api#39", "Decide on the unknown test app"),
                    (55, "Demo", "svc#12", "Tracker sibling issue"),
                    (54, "Demo", "same#14", "Same repo twice is unambiguous"),
                    (53, "Demo", "api#48", "Still open in sibling"),
                    (52, "Demo", "api#95", "Merged PR in sibling"),
                    (51, "Demo", "amb#7", "Ambiguous tag stays"),
                    (50, "Demo", "unrel#5", "Unrelated project tag stays"),
                    (49, "Demo", "admin#1", "Own group tag wins"))
        r, sent = self.run_verdict("admin")
        needs = self.needs(sent)
        for gone in ("Decide on the unknown test app", "Tracker sibling issue", "Same repo twice is unambiguous"):
            self.assertNotIn(gone, needs)
        for kept in ("Still open in sibling", "Merged PR in sibling", "Ambiguous tag stays",
                     "Unrelated project tag stays", "Own group tag wins"):
            self.assertIn(kept, needs)
        self.assertTrue(needs.startswith(": 5"), needs)
        self.assertIn("api#39", r.stderr)

    def test_missing_or_unreadable_ledger_is_no_items_and_no_error(self):
        self.conf()
        r, sent = self.run_verdict()  # no ledger file written
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("3. Needs you: nothing.", sent)
        os.remove(f"{self.fake}/sent.txt")
        os.makedirs(f"{self.d}/ledger.md")  # a directory cannot be read as a file
        r, sent = self.run_verdict()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("3. Needs you: nothing.", sent)

    def test_ledger_item_and_tracker_row_for_the_same_thing_are_listed_once(self):
        self.conf("TRACKER_REPO=acme/tracker\nCODE_REPO=acme/app\n")
        self.blocked(("T-002", "Pick a provider", "", "needs founder: choose a provider"),     # named by task id
                     ("#39", "Unknown app on the webhook", "", "issue label agent:blocked"),   # named as app#39 (the code repo ends in app)
                     ("T-010", "Ship the thing", "#7", "needs founder: look at the PR"),       # named by its PR URL
                     ("#40", "Another issue", "", "issue label agent:blocked"),                # app#40 is not named: other#40 is another repo
                     ("T-003", "Not in the ledger", "", "needs founder: sign off"))
        self.ledger((8, "demo", "T-002 (PR #50)", "Choose the provider"),
                    (7, "demo", "app#39", "Decide on the unknown webhook app"),
                    (6, "demo", "https://github.com/acme/app/pull/7", "Review the ship PR"),
                    (5, "demo", "other#40", "A different repo's issue 40"))
        _, sent = self.run_verdict()
        n = self.needs(sent)
        self.assertIn("3. Needs you: 6.", sent)
        self.assertEqual(n.count("choose a provider"), 0)  # the tracker row's blocker text: the ledger line won
        self.assertEqual(n.count("Choose the provider"), 1)
        self.assertEqual(n.count("Decide on the unknown webhook app"), 1)
        self.assertNotIn("Unknown app on the webhook", n)
        self.assertEqual(n.count("Review the ship PR"), 1)
        self.assertNotIn("Ship the thing", n)
        self.assertIn("Another issue", n)       # the row stays: only a different repo's #40 is in the ledger
        self.assertIn("A different repo's issue 40", n)
        self.assertIn("T-003 Not in the ledger: needs founder: sign off", n)
        # the ledger line without a URL of its own takes the tracker row's link; one with a URL keeps it
        self.assertIn("Decide on the unknown webhook app (7d) https://github.com/acme/app/issues/39", n)
        self.assertIn("Review the ship PR (6d) https://github.com/acme/app/pull/7", n)
        self.assertEqual(n.count("https://github.com/acme/app/pull/7"), 1)

    def test_tracker_row_with_a_pr_links_to_it_and_lists_oldest_first(self):
        self.conf("TRACKER_REPO=acme/tracker\nCODE_REPO=acme/app\n")
        self.blocked(("T-010", "Ship the thing", "#7", "needs founder: look at the PR"))
        self.ledger((20, "demo", "x", "Oldest ledger ask"), (1, "demo", "x", "Newest ledger ask"))
        _, sent = self.run_verdict()
        lines = [l for l in self.needs(sent).splitlines() if l[:2] in ("1)", "2)", "3)")]
        self.assertEqual(len(lines), 3, sent)
        self.assertTrue(lines[0].startswith("1) Oldest ledger ask (20d)"), lines)
        self.assertTrue(lines[1].startswith("2) Newest ledger ask (1d)"), lines)
        self.assertEqual(lines[2], "3) T-010 Ship the thing: needs founder: look at the PR https://github.com/acme/app/pull/7")  # no age: not dated

    def test_tracker_rows_the_digest_hides_are_not_listed_and_a_default_date_is_told(self):
        # T-113: the tracker marks each Blocked row: digest null = not shown, "" = shown, text = shown with it; no key = an older tracker
        self.conf("TRACKER_REPO=acme/tracker\nCODE_REPO=acme/app\n")
        rows = [("T-001", "Hidden one", None), ("T-002", "Shown one", ""), ("T-003", "Told once", "takes the default on 2026-12-12"),
                ("T-004", "Old tracker", "absent")]
        write(f"{self.fake}/tracker.json", json.dumps({"next": {"kind": "NONE"}, "changes": [], "blocked": [
            {"task": t, "title": ti, "status": "Blocked", "pr": "", "blocker": "needs founder: q", "updated": "",
             **({} if d == "absent" else {"digest": d})} for t, ti, d in rows]}))
        _, sent = self.run_verdict()
        n = self.needs(sent)
        self.assertNotIn("T-001", n)
        self.assertIn("T-002 Shown one: needs founder: q", n)
        self.assertIn("T-003 Told once: needs founder: q (takes the default on 2026-12-12)", n)
        self.assertIn("T-004 Old tracker", n)

    def test_failing_pr_and_ledger_item_share_one_numbered_list(self):
        self.conf()
        draft = self.pr(8, "feat: add gadget", state="OPEN")
        draft["isDraft"] = True
        self.set_prs([draft])
        self.ledger((4, "demo", "x", "Send the keys"))
        _, sent = self.run_verdict()
        self.assertIn("3. Needs you: 2.", sent)
        self.assertIn("1) add gadget: it is still a draft https://github.com/acme/app/pull/8", sent)
        self.assertIn("2) Send the keys (4d)", sent)

    def test_at_most_ten_lines_then_plus_n_more(self):
        self.conf()
        self.ledger(*[(30 - i, "demo", "x", f"Ask number {i:02d}") for i in range(12)])
        _, sent = self.run_verdict()
        n = self.needs(sent)
        self.assertIn("3. Needs you: 12.", sent)
        numbered = [l for l in n.splitlines() if l[:1].isdigit() and ") " in l[:4]]
        self.assertEqual(len(numbered), 10, n)
        self.assertTrue(numbered[0].startswith("1) Ask number 00 (30d)"), numbered)  # oldest first
        self.assertTrue(numbered[9].startswith("10) Ask number 09 (21d)"), numbered)
        self.assertNotIn("Ask number 10", n)
        self.assertEqual(n.strip().splitlines()[-1], "+2 more")

    def test_long_text_is_cut_and_a_non_url_ref_adds_no_link(self):
        self.conf()
        self.ledger((1, "demo", "api#9", "Long " + "word " * 40))
        _, sent = self.run_verdict()
        line = [l for l in sent.splitlines() if l.startswith("1) Long")][0]
        self.assertLessEqual(len(line), 3 + 90 + len(" (1d)"), line)
        self.assertTrue(line.endswith("… (1d)"), line)
        self.assertNotIn("http", line)

    def test_dry_run_prints_instead_of_sending(self):
        self.conf()
        r, sent = self.run_verdict(dry=True)
        self.assertEqual(sent, "")
        self.assertIn("1. Finished", r.stdout)


if __name__ == "__main__":
    unittest.main()
