#!/usr/bin/env python3
"""Tests for the 2026-10-29 routine audit fixes: python3 -m unittest test_routine_fixes
  - claude-routine probe_verdict / probe_ok: what a one-word haiku answer means (bash 4+, GNU date: run on the VPS)
  - claude-routine rotate: the account list starts after the last run's account (round-robin, 2026-11-10)
  - claude-routine live_run: a working run with a record under 45 min old must not be stopped
  - worktree-holds --clean: a squash-merged worktree is clean; a routine worktree under work/wt/ holds nothing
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

    def test_t272_untracked_claude_dir_alone_is_clean(self):
        # 2026-12-22: oplify-api's kept folder held only an untracked .claude/ and nothing ahead: a false "recover unsaved work"
        wt = f"{self.d}/work/wt/x-t272a"
        self.add_wt(wt, "feat/t272a-x", commit=False)
        write(f"{wt}/.claude/settings.local.json", "{}")
        write(f"{wt}/.claude/worktrees/w/f", "x")
        write(f"{wt}/node_modules/.keep", "")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_t272_tracked_edit_next_to_claude_dir_still_not_clean(self):
        wt = f"{self.d}/work/wt/x-t272b"
        self.add_wt(wt, "feat/t272b-x", commit=False)
        write(f"{wt}/.claude/settings.local.json", "{}")
        write(f"{wt}/a.txt", "edited")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("feat/t272b-x", r.stdout)
        self.assertIn("1 uncommitted file", r.stdout)

    def test_t272_new_file_under_claude_dir_is_real_work(self):
        # repos such as FounderOS track .claude/rules and .claude/reviews: a new file there is unsaved work
        wt = f"{self.d}/work/wt/x-t272e"
        self.add_wt(wt, "feat/t272e-x", commit=False)
        write(f"{wt}/.claude/reviews/pr-1-review.md", "x")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_t272_detached_commit_is_named(self):
        wt = f"{self.d}/work/wt/x-t272f"
        self.add_wt(wt, "feat/t272f-x")
        self.g("checkout", "-q", "--detach", cwd=wt)
        self.g("branch", "-D", "feat/t272f-x", cwd=self.clone)
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("detached at", r.stdout)
        self.assertIn("work", r.stdout)  # the commit subject

    def test_t272_head_on_any_origin_branch_is_clean_even_when_upstream_is_another(self):
        # the branch tracks origin/feat/t272c-x (behind), but its HEAD is already on origin/main: nothing is only here
        wt = f"{self.d}/work/wt/x-t272c"
        self.add_wt(wt, "feat/t272c-x", commit=False)
        self.g("push", "-q", "-u", "origin", "feat/t272c-x", cwd=wt)
        write(f"{wt}/b.txt", "c")
        self.g("add", "b.txt", cwd=wt)
        self.g("commit", "-qm", "later", cwd=wt)
        self.g("push", "-q", "origin", "HEAD:main", cwd=wt)
        self.g("fetch", "-q", cwd=wt)
        self.assertEqual(self.g("rev-list", "--count", "@{u}..HEAD", cwd=wt), "1")  # the old count
        r = self.clean(wt)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_t272_unpushed_commit_names_branch_and_count(self):
        wt = f"{self.d}/work/wt/x-t272d"
        self.add_wt(wt, "feat/t272d-x")
        write(f"{wt}/c.txt", "c")
        r = self.clean(wt)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("feat/t272d-x", r.stdout)
        self.assertIn("1 commit(s) not on GitHub, 1 uncommitted file(s)", r.stdout)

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


if __name__ == "__main__":
    unittest.main()
