#!/usr/bin/env python3
"""Tests for the per-project routine config (2026-10-31): python3 routines/ready/test_routine_config.py
  - routine-schedule: SCHEDULE="03:04 15:00" becomes one OnCalendar line per time (and the timer drop-in), a calendar string
    stays one line, garbage is refused
  - claude-routine slot_busy: a timer slot that fires while the lead is working prints one line and skips (bash 4+, GNU date)
  - routine-new on an EMPTY code repo with a fake gh/ssh: first commit, integration branch, private tracker repo seeded,
    protection, conf with routine + tracker keys, no GitHub labels, guard policy installed and checked, steps left listed
  - routine-new --paused writes PAUSED=1 (timer installed but disabled) and lists arming it as a step left
  - routine-new --dry-run writes nothing and prints every action; refused protection stops unless --allow-unprotected
  - routine-policy refuses a tracker conf (CODE_REPO) whose repo has no GUARD_REPOS entry
No network: gh, ssh and systemd-analyze are fakes on PATH.
"""
import base64
import datetime
import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SCHEDULE = os.path.join(ROOT, "routines", "bin", "routine-schedule")
ROUTINE = os.path.join(ROOT, "routines", "bin", "claude-routine")
NEW = os.path.join(ROOT, "routine-new")


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def extract(script, *names):
    """The text of the top-level bash functions `name() {` … `^}` from the script."""
    out, grab = [], False
    for line in read(script).splitlines():
        if any(line.startswith(n + "() {") for n in names):
            grab = True
        if grab:
            out.append(line)
            if line == "}":
                grab = False
    return "\n".join(out)


def read(path):
    with open(path) as f:
        return f.read()


def gnu_bash():
    r = subprocess.run(["bash", "-c", 'echo "${BASH_VERSINFO[0]}"; date -d "2026-01-01T00:00:00Z" +%s'], capture_output=True, text=True)
    lines = r.stdout.split()
    return r.returncode == 0 and len(lines) == 2 and int(lines[0]) >= 4


def sched(*args, path):
    return subprocess.run([SCHEDULE, *args], capture_output=True, text=True, env=dict(os.environ, PATH=path))


class ScheduleParsing(unittest.TestCase):
    def setUp(self):
        # a PATH with no systemd-analyze (macOS) so the format checks are what is tested
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = self.tmp.name
        for tool in ("bash", "env", "cat", "printf"):
            p = shutil.which(tool)
            if p:
                os.symlink(p, os.path.join(self.bin, tool))

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_time(self):
        r = sched("03:04", path=self.bin)
        self.assertEqual((r.returncode, r.stdout), (0, "*-*-* 03:04:00 UTC\n"), r.stderr)

    def test_two_times_and_zone(self):
        r = sched("03:04 15:00", "Europe/Amsterdam", path=self.bin)
        self.assertEqual((r.returncode, r.stdout), (0, "*-*-* 03:04:00 Europe/Amsterdam\n*-*-* 15:00:00 Europe/Amsterdam\n"), r.stderr)

    def test_calendar_string_stays_one_line(self):
        for legacy in ("*-*-* 02:00:00 UTC", "Mon..Fri *-*-* 02:00:00 UTC", "*-*-* *:00/30:00"):
            r = sched(legacy, "Asia/Kolkata", path=self.bin)  # SCHEDULE_TZ is ignored for it
            self.assertEqual((r.returncode, r.stdout), (0, legacy + "\n"), r.stderr)

    def test_garbage_is_refused(self):
        for bad in ("", "  ", "3:04", "24:00", "03:60", "03:04,15:00", "0304", "noon", "03:04 junk"):
            r = sched(bad, path=self.bin)
            self.assertEqual(r.returncode, 2, f"{bad!r}: {r.stdout} {r.stderr}")
            self.assertEqual(r.stdout, "")
            self.assertIn("routine-schedule:", r.stderr)

    def test_garbage_zone_is_refused(self):
        r = sched("03:04", "UTC; touch x", path=self.bin)
        self.assertEqual(r.returncode, 2)
        self.assertIn("zone", r.stderr)

    def test_systemd_has_the_last_word(self):
        write(f"{self.bin}/systemd-analyze", '#!/bin/sh\n[ "$2" = "*-*-* 03:04:00 Nowhere/Land" ] && exit 1\nexit 0\n', 0o755)
        r = sched("03:04", "Nowhere/Land", path=self.bin)
        self.assertEqual(r.returncode, 2)
        self.assertIn("systemd does not accept", r.stderr)
        self.assertEqual(sched("03:04", "UTC", path=self.bin).returncode, 0)

    def test_dropin_clears_the_template_then_lists_every_time(self):
        r = sched("--dropin", "03:04 15:00", path=self.bin)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "[Timer]\nOnCalendar=\nOnCalendar=*-*-* 03:04:00 UTC\nOnCalendar=*-*-* 15:00:00 UTC\n")

    def test_dropin_for_a_calendar_string_is_one_line(self):
        r = sched("--dropin", "*-*-* 02:00:00 UTC", path=self.bin)
        self.assertEqual(r.stdout, "[Timer]\nOnCalendar=\nOnCalendar=*-*-* 02:00:00 UTC\n")


@unittest.skipUnless(gnu_bash(), "needs bash 4+ and GNU date (the VPS)")
class SlotSkip(unittest.TestCase):
    def run_slot(self, state, age_min):
        d = tempfile.mkdtemp()
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            ts = (now - datetime.timedelta(minutes=age_min)).strftime("%Y-%m-%dT%H:%M:%SZ")
            write(f"{d}/state.json", '{"state": "%s"}' % state)
            write(f"{d}/t.jsonl", '{"type":"assistant","timestamp":"%s"}\n' % ts)
            funcs = extract(ROUTINE, "newest_record", "live_run", "slot_busy")
            r = subprocess.run(["bash", "-c", f'set -uo pipefail\n{funcs}\nslot_busy demo alt abc123 {d}/state.json {d}/t.jsonl; echo "rc=$?"'],
                               capture_output=True, text=True)
            return r.stdout.strip().splitlines()
        finally:
            shutil.rmtree(d)

    def test_live_lead_skips_with_one_line_naming_the_run(self):
        out = self.run_slot("working", 10)
        self.assertEqual(len(out), 2, out)
        self.assertRegex(out[0], r"^claude-routine: slot skipped, demo run abc123 \(alt\) is still working \(last record \d+ min ago\)")
        self.assertEqual(out[1], "rc=0")

    def test_stale_or_stopped_lead_does_not_skip(self):
        self.assertEqual(self.run_slot("working", 90), ["rc=1"])
        self.assertEqual(self.run_slot("stopped", 1), ["rc=1"])


class SlotSkipWiring(unittest.TestCase):
    def test_the_start_loop_exits_zero_on_a_busy_slot(self):
        src = read(ROUTINE)
        self.assertIn('slot_busy "$name" "$p" "$id" "$st" "$f"; then exit 0; fi', src)


class Goal(unittest.TestCase):
    """GOAL in a routine's conf: refused without a turn cap, in print mode, or too long for /goal."""

    def check(self, goal, mode="", prompt="Do the job."):
        funcs = extract(os.path.join(ROOT, "setup-claude-routines"), "check_goal")
        d = tempfile.mkdtemp()
        try:
            write(f"{d}/p.md", prompt)
            return subprocess.run(["bash", "-c", f'set -uo pipefail\n{funcs}\ncheck_goal demo "$1" "$2" "$3"', "x", goal, mode, f"{d}/p.md"],
                                  capture_output=True, text=True)
        finally:
            shutil.rmtree(d)

    def test_no_goal_and_a_capped_goal_pass(self):
        for goal in ("", "the report was sent, or stop after 40 turns"):
            self.assertEqual(self.check(goal).returncode, 0, goal)

    def test_no_turn_cap_is_refused(self):
        r = self.check("the report was sent")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stop after N turns", r.stderr)

    def test_print_mode_is_refused(self):
        r = self.check("x, or stop after 5 turns", mode="print")
        self.assertEqual(r.returncode, 1)
        self.assertIn("MODE=print", r.stderr)

    def test_too_long_is_refused(self):
        r = self.check("x, or stop after 5 turns", prompt="p" * 3990)
        self.assertEqual(r.returncode, 1)
        self.assertIn("/goal takes 4000", r.stderr)

    def test_claude_routine_passes_the_goal_to_the_session(self):
        src = read(ROUTINE)
        self.assertIn('[ -z "$GOAL" ] || task="/goal $task Done when: $GOAL"', src)
        self.assertIn('-- "$task" </dev/null', src)


class ProdKeys(unittest.TestCase):
    """T-111: a build routine's conf (one with BASE) must carry PROD_BRANCH and PROMOTE=auto|tap; setup-claude-routines refuses the install."""

    def check(self, base, prod, promote):
        funcs = extract(os.path.join(ROOT, "setup-claude-routines"), "check_prod_keys")
        return subprocess.run(["bash", "-c", f'set -uo pipefail\n{funcs}\ncheck_prod_keys demo "$1" "$2" "$3"', "x", base, prod, promote],
                              capture_output=True, text=True)

    def test_complete_conf_and_non_build_conf_pass(self):
        self.assertEqual(self.check("beta", "main", "auto").returncode, 0)
        self.assertEqual(self.check("beta", "production", "tap").returncode, 0)
        self.assertEqual(self.check("", "", "").returncode, 0)  # no BASE: not a build routine

    def test_missing_or_bad_values_are_reported(self):
        for prod, promote in (("", "auto"), ("main", ""), ("main", "maybe")):
            r = self.check("beta", prod, promote)
            self.assertEqual(r.returncode, 1, (prod, promote))
            self.assertIn("PROD_BRANCH", r.stderr)

    def test_setup_refuses_instead_of_warning(self):
        # behaviour is run end to end in routines/tests/test-vps-scripts.sh
        src = read(os.path.join(ROOT, "setup-claude-routines"))
        self.assertIn('check_prod_keys "$n" "${BASE:-}" "${PROD_BRANCH:-}" "${PROMOTE:-}" || exit 1', src)
        self.assertNotIn("WARNING: routine", src)


class Paused(unittest.TestCase):
    """PAUSED=1 in a routine's conf: definition and drop-in stay, the timer does not run."""
    SETUP = os.path.join(ROOT, "setup-claude-routines")

    def run_bash(self, script):
        d = tempfile.mkdtemp()
        try:
            log = f"{d}/calls.log"
            fakes = "\n".join(f'{t}() {{ echo "{t} $*" >> "{log}"; }}' for t in ("claude", "systemctl", "git", "flock"))
            r = subprocess.run(["bash", "-c", f"set -uo pipefail\n{fakes}\n{script}"], capture_output=True, text=True)
            calls = read(log).splitlines() if os.path.exists(log) else []
            return r, calls
        finally:
            shutil.rmtree(d)

    def paused_run(self, paused_line):
        funcs = extract(ROUTINE, "exit_if_paused")
        return self.run_bash(f'{funcs}\n{paused_line}\nexit_if_paused demo\necho reached')

    def test_claude_routine_exits_zero_with_one_line_and_starts_nothing(self):
        r, calls = self.paused_run("PAUSED=1")
        self.assertEqual((r.returncode, r.stdout, calls), (0, "", []), r.stderr)
        self.assertEqual(r.stderr.strip(), "claude-routine: demo is paused (PAUSED=1)")

    def test_claude_routine_runs_on_when_unset_or_zero(self):
        for line in ("PAUSED=", "PAUSED=0", "unset PAUSED"):
            r, _ = self.paused_run(line)
            self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "reached", ""), line)

    def test_claude_routine_checks_after_the_conf_is_read_and_before_the_lock(self):
        src = read(ROUTINE)
        i, j, k = src.index('source "$D/$1.conf"'), src.index('exit_if_paused "$1"'), src.index("flock -w 200")
        self.assertLess(i, j)
        self.assertLess(j, k)

    def settle(self, paused):
        funcs = extract(self.SETUP, "settle")
        fake_arm = 'arm() { echo "arm $1" >> "$LOG"; }'
        d = tempfile.mkdtemp()
        try:
            log = f"{d}/calls.log"
            fake_sc = 'systemctl() { if [ "$1" = show ]; then echo soon; else echo "systemctl $*" >> "$LOG"; fi; }'
            r = subprocess.run(["bash", "-c", f"set -uo pipefail\nLOG={log}\n{fake_arm}\n{fake_sc}\n{funcs}\nsettle claude-routine@demo.timer {paused} demo"],
                               capture_output=True, text=True)
            return r, (read(log).splitlines() if os.path.exists(log) else [])
        finally:
            shutil.rmtree(d)

    def test_setup_disables_a_paused_timer_instead_of_arming_it(self):
        r, calls = self.settle(1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, ["systemctl disable --now claude-routine@demo.timer"])
        self.assertEqual(r.stdout.strip(), "claude-routine@demo.timer: off (PAUSED=1 or DISPATCH=1 in demo.conf)")

    def test_dispatch_one_turns_the_fixed_timer_off(self):
        # T-92: the line that reads each conf's schedule reports a DISPATCH=1 routine as paused, so settle disables it.
        import re
        line = next(l for l in read(self.SETUP).splitlines() if "read -r paused" in l)
        snippet = re.search(r"bash -c '(.*)' _ \"\$c\"", line).group(1)
        d = tempfile.mkdtemp()
        try:
            for conf, want in (('SCHEDULE="01:30"\nDISPATCH=1\n', "1"), ('SCHEDULE="01:30"\n', "0"),
                               ('SCHEDULE="01:30"\nPAUSED=1\nDISPATCH=0\n', "1")):
                with open(f"{d}/c.conf", "w") as f:
                    f.write(conf)
                r = subprocess.run(["bash", "-c", snippet, "_", f"{d}/c.conf"], capture_output=True, text=True)
                self.assertEqual(r.stdout.splitlines()[2], want, conf)
        finally:
            shutil.rmtree(d)

    def test_setup_arms_an_unpaused_timer(self):
        r, calls = self.settle(0)
        self.assertEqual(calls, ["arm claude-routine@demo.timer"])
        self.assertEqual(r.stdout.strip(), "claude-routine@demo.timer next: soon")

    def test_setup_keeps_the_drop_in_for_a_paused_routine_and_skips_its_rearm(self):
        src = read(self.SETUP)
        # the drop-in is written before the paused flag is looked at; the rearm loop skips paused timers
        self.assertLess(src.index('sched_dropin "claude-routine@$n.timer"'), src.index('paused_units="$paused_units'))
        self.assertIn('*" $t "*) continue', src)


FAKE_GH = r'''#!/usr/bin/env python3
"""A fake gh with one state file ($FAKE_STATE): repos, branches, files, calls."""
import json, os, sys
SP = os.environ["FAKE_STATE"]
S = json.load(open(SP))
a = sys.argv[1:]
S["calls"].append(" ".join(a))
def save(): json.dump(S, open(SP, "w"))
def flag(name):
    return a[a.index(name) + 1] if name in a else None
def field(prefix):
    return next(x for x in a if x.startswith(prefix))[len(prefix):]
def fail(msg, code=1):
    save(); sys.stderr.write(msg + "\n"); sys.exit(code)
def out(s=""):
    save(); print(s); sys.exit(0)
if a[:2] == ["repo", "view"]:
    r = a[2]
    if r not in S["repos"]: fail("Could not resolve to a Repository")
    out("ADMIN" if "-q" in a else json.dumps({"name": r}))
if a[:2] == ["repo", "create"]:
    S["repos"][a[2]] = {"private": "--private" in a, "default": "main", "branches": {}, "files": {}}
    out()
if a[0] == "api":
    method = flag("-X") or "GET"
    path = next(x for x in a[1:] if x.startswith("repos/"))
    parts = path.split("/")
    repo = "/".join(parts[1:3]); rest = "/".join(parts[3:])
    R = S["repos"].get(repo) or fail("Not Found")
    if rest == "":
        out(R["default"])
    if rest == "branches":
        out(str(len(R["branches"])))
    if rest.startswith("branches/") and rest.endswith("/protection"):
        b = rest[len("branches/"):-len("/protection")]
        if R.get("free_private"):  # GitHub's answer for a private repo on a free plan, to the read and the write
            fail("gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)")
        if method == "PUT":
            R.setdefault("protection", {})[b] = json.loads(sys.stdin.read()); out()
        if b in R.get("protection", {}): out("{}")
        fail("gh: Branch not protected (HTTP 404)")
    if rest.startswith("branches/"):
        b = rest[len("branches/"):]
        if b in R["branches"]: out()
        fail("Branch not found (HTTP 404)")
    if rest.startswith("git/ref/heads/"):
        b = rest[len("git/ref/heads/"):]
        out(R["branches"][b]) if b in R["branches"] else fail("Not Found")
    if rest == "git/refs" and method == "POST":
        R["branches"][field("ref=refs/heads/")] = field("sha=")
        out()
    if rest.startswith("contents/"):
        f = rest[len("contents/"):]
        if method == "PUT":
            R["files"][f] = field("content=")
            if not R["branches"]: R["branches"][R["default"]] = "0000001"
            out()
        if f in R["files"]: out("fakesha")
        fail("Not Found (HTTP 404)")
fail("fake gh: unhandled " + " ".join(a), 99)
'''

FAKE_SSH = r'''#!/usr/bin/env python3
"""A fake ssh: runs nothing; logs the command and stdin, answers the few questions routine-new asks."""
import os, sys
cmd = sys.argv[-1]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
with open(os.environ["FAKE_SSH_LOG"], "a") as f:
    f.write("CMD " + cmd + "\n")
if "viewerPermission" in stdin:
    print("ADMIN")
elif "git clone" in stdin:
    print("5. cloned (fake)")
sys.exit(0)
'''

FAKE_TRACKER = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE_TRACKER_LOG"
case $1 in
  migrate) echo "added columns: Holder, Environment" ;;
  next) echo "NEXT NEW T-1"; echo "NEW T-1 | Replace this example row with your first task" ;;
esac
'''


class RoutineNewEmptyRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.bin = f"{d}/bin"
        write(f"{self.bin}/gh", FAKE_GH, 0o755)
        write(f"{self.bin}/ssh", FAKE_SSH, 0o755)
        write(f"{self.bin}/tracker", FAKE_TRACKER, 0o755)
        write(f"{self.bin}/systemd-analyze", "#!/bin/sh\nexit 0\n", 0o755)
        self.state = f"{d}/state.json"
        write(self.state, json.dumps({"calls": [], "repos": {"acme/shop": {"private": True, "default": "main", "branches": {}, "files": {}}}}))
        self.confs = f"{d}/confs"
        os.makedirs(self.confs)
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_STATE=self.state, FAKE_SSH_LOG=f"{d}/ssh.log",
                        ROUTINE_SKILLS_DIR=f"{d}/skills", SYNC_AGENT_RULES=f"{d}/none", FAKE_TRACKER_LOG=f"{d}/tracker.log", TRACKER_BIN=f"{self.bin}/tracker",
                        AGENT_RULES_HOST="vps-test", AGENT_SETUP_ENV=f"{d}/none", ROUTINE_CONF_DIR=self.confs,
                        HOME=f"{d}/home")  # routine-policy --install writes $HOME/.claude/hooks
        self.env.pop("AGENT_OVERLAY_DIR", None)

    def tearDown(self):
        self.tmp.cleanup()

    def new(self, *args):
        # T-111: --prod-branch and --promote are required; a test that does not pass its own gets main/auto
        extra = []
        if "--prod-branch" not in args:
            extra += ["--prod-branch", "main"]
        if "--promote" not in args:
            extra += ["--promote", "auto"]
        return subprocess.run([NEW, *args, *extra], capture_output=True, text=True, env=self.env, stdin=subprocess.DEVNULL)

    def new_raw(self, *args):
        return subprocess.run([NEW, *args], capture_output=True, text=True, env=self.env, stdin=subprocess.DEVNULL)

    def st(self):
        return json.loads(read(self.state))

    def conf(self, name="shop-daily"):
        return read(f"{self.confs}/{name}.conf")

    def test_empty_repo_two_times_no_labels(self):
        r = self.new("acme/shop", "beta", "03:04 15:00", "--no-deploy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        s = self.st()
        shop, trk = s["repos"]["acme/shop"], s["repos"]["acme/shop-tracker"]
        # the empty repo got a first commit, then the integration branch cut from it
        self.assertIn("README.md", shop["files"])
        self.assertEqual(sorted(shop["branches"]), ["beta", "main"])
        self.assertEqual(shop["branches"]["beta"], shop["branches"]["main"])
        self.assertIn("beta", shop["protection"])
        # the tracker repo is private and seeded with the header and one example row
        self.assertTrue(trk["private"])
        lines = base64.b64decode(trk["files"]["backlog.csv"]).decode().splitlines()
        self.assertEqual(lines[0], "Task ID,Title,Status,Depends on,Milestone")
        self.assertTrue(lines[1].startswith("T-1,"))
        self.assertEqual(len(lines), 2)
        # no labels anywhere
        self.assertNotIn("label", "\n".join(s["calls"]))
        skill = read(f"{self.confs}/shop-daily.facts.md")
        self.assertTrue(skill.startswith("## Project facts (shop-daily)"), skill[:120])
        self.assertNotIn("gh label", skill)
        self.assertNotIn("--label", skill)
        self.assertNotIn("agent-jobs/shop-daily", skill)
        self.assertNotIn("{{", skill)
        self.assertFalse(os.path.exists(f"{self.d}/skills"))
        self.assertIn("Load the `project-run` skill", read(f"{self.confs}/shop-daily.md"))
        # the conf carries routine keys and tracker keys
        c = self.conf()
        for want in ('SCHEDULE="03:04 15:00"', "SCHEDULE_TZ=UTC", "REPO=shop", "BASE=beta",
                     "TRACKER_REPO=acme/shop-tracker", "TRACKER_PATH=backlog.csv", "CODE_REPO=acme/shop",
                     "WORK_BASE=beta", r"GUARD_REPOS=('acme/shop|bases=beta main|branch=^feat/t(\d+)-')"):
            self.assertIn(want, c)
        chk = subprocess.run(["bash", "-c", 'source "$1"; echo "$TRACKER_REPO $SCHEDULE ${GUARD_REPOS[0]}"', "_", f"{self.confs}/shop-daily.conf"],
                             capture_output=True, text=True)
        self.assertEqual(chk.stdout.strip(), r"acme/shop-tracker 03:04 15:00 acme/shop|bases=beta main|branch=^feat/t(\d+)-")
        # migrate ran on the draft conf before anything was written, then next as the last step
        tl = read(f"{self.d}/tracker.log").splitlines()
        self.assertTrue(tl[0].startswith("migrate --project shop-daily --conf "), tl)
        self.assertTrue(tl[-1].startswith(f"next --project shop-daily --conf {self.confs}/shop-daily.conf"), tl)
        self.assertIn("NEXT NEW T-1", r.stdout)
        self.assertIn("Done.", r.stdout)
        # --no-deploy still installs the guard policy, and the repo is in it
        pol = json.loads(read(f"{self.d}/home/.claude/hooks/routine-policy.json"))
        self.assertEqual(pol["repos"]["acme/shop"], {"bases": ["beta", "main"], "branch": r"^feat/t(\d+)-", "promote": "auto"})
        self.assertIn("/opt/agent-rules/hooks/routine-policy.json", read(f"{self.d}/ssh.log"))
        self.assertIn("guard policy lists acme/shop on the laptop and on vps-test", r.stdout)
        # exactly two steps left: the job contract and the tracker rows
        self.assertIn("== left for you (2)", r.stdout)
        self.assertIn("https://github.com/acme/shop-tracker/edit/main/backlog.csv", r.stdout)

    def test_prod_branch_wins_over_the_default_branch_and_project_run_loads(self):
        # T-157: a repo whose default branch is its integration branch (beta) with --prod-branch production must say
        # production everywhere, never "beta -> beta"; and the routine is the shared project-run skill plus a facts file,
        # not per-project <name>-run / <name>-task skills (retired by T-95).
        s = self.st(); s["repos"]["acme/shop"]["default"] = "beta"; write(self.state, json.dumps(s))
        r = self.new("acme/shop", "beta", "13:30", "--no-deploy", "--prod-branch", "production", "--promote", "tap")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        facts = read(f"{self.confs}/shop-daily.facts.md")
        self.assertTrue(facts.startswith("## Project facts (shop-daily)"), facts[:80])
        self.assertIn("| production branch", facts)
        row = next(l for l in facts.splitlines() if l.startswith("| production branch"))
        self.assertIn("`production`", row)
        self.assertIn("`beta` -> `production`", facts)
        self.assertNotIn("`beta` -> `beta`", facts)
        self.assertNotIn("`beta` → `beta`", facts)
        self.assertNotIn("Never push to `beta`", facts)
        self.assertNotIn("{{", facts)
        prompt = read(f"{self.confs}/shop-daily.md")
        self.assertIn("Load the `project-run` skill (Skill tool) with the argument `shop-daily`", prompt.splitlines()[0])
        self.assertIn("/etc/claude-routines/shop-daily.facts.md", prompt)
        self.assertLessEqual(len(prompt), 600)
        for k in ("run", "task"):
            self.assertFalse(os.path.exists(f"{self.d}/skills/shop-daily-{k}"), k)
        self.assertNotIn("shop-daily-run", r.stdout + prompt + facts)

    def test_without_prod_branch_difference_nothing_says_beta_to_beta(self):
        # --prod-branch main with default main: the facts name main as production and beta as integration
        r = self.new("acme/shop", "beta", "13:30", "--no-deploy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        facts = read(f"{self.confs}/shop-daily.facts.md")
        self.assertIn("`beta` -> `main`", facts)

    def test_remove_deletes_the_facts_file_too(self):
        # --remove would run setup-claude-routines (the real VPS), so check the rm line in the source instead
        src = read(NEW)
        self.assertIn('rm -f "$DEFS/$name.conf" "$DEFS/$name.md" "$DEFS/$name.facts.md"', src)
        self.assertNotIn("-run/SKILL.md", src)
        self.assertNotIn("-task/SKILL.md", src)

    def test_conf_carries_prod_branch_and_promote(self):
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy", "--promote", "tap")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        c = self.conf()
        self.assertIn("PROD_BRANCH=main", c)
        self.assertIn("PROMOTE=tap", c)

    def test_without_prod_branch_or_promote_nothing_is_written(self):
        for args in (["--promote", "auto"], ["--prod-branch", "main"], []):
            r = self.new_raw("acme/shop", "beta", "03:04", "--no-deploy", *args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("--prod-branch", r.stderr + r.stdout)
            self.assertFalse(os.path.exists(f"{self.confs}/shop-daily.conf"), args)

    def test_promote_must_be_auto_or_tap(self):
        r = self.new_raw("acme/shop", "beta", "03:04", "--no-deploy", "--prod-branch", "main", "--promote", "maybe")
        self.assertEqual(r.returncode, 1)
        self.assertIn("auto or tap", r.stderr)
        self.assertFalse(os.path.exists(f"{self.confs}/shop-daily.conf"))

    def test_tap_promotion_does_not_join_automerge_promote(self):
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy", "--promote", "tap")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        env = read(f"{self.confs}/routines.env")
        self.assertIn('"acme/shop"', env)
        self.assertNotIn("acme/shop:promote", env)

    def test_auto_promotion_joins_automerge_promote(self):
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("acme/shop:promote", read(f"{self.confs}/routines.env"))

    def test_paused_writes_paused_1_and_lists_arming_as_a_step_left(self):
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy", "--paused")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        chk = subprocess.run(["bash", "-c", 'source "$1"; echo "${PAUSED:-unset}"', "_", f"{self.confs}/shop-daily.conf"],
                             capture_output=True, text=True)
        self.assertEqual(chk.stdout.strip(), "1")
        self.assertIn("== left for you (3)", r.stdout)
        self.assertIn("Arm the timer: delete PAUSED=1", r.stdout)

    def test_without_paused_the_conf_has_no_paused_key(self):
        self.assertEqual(self.new("acme/shop", "beta", "03:04", "--no-deploy").returncode, 0)
        self.assertNotIn("PAUSED", self.conf())

    def test_dry_run_writes_nothing_and_prints_every_action(self):
        r = self.new("acme/shop", "beta", "03:04", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        writes = [c for c in self.st()["calls"] if "-X PUT" in c or "-X POST" in c or c.startswith("repo create")]
        self.assertEqual(writes, [])
        self.assertEqual(os.listdir(self.confs), [])
        self.assertFalse(os.path.exists(f"{self.d}/skills"))
        self.assertFalse(os.path.exists(f"{self.d}/tracker.log"))
        self.assertFalse(os.path.exists(f"{self.d}/home/.claude/hooks/routine-policy.json"))
        for want in ("would: create the first commit", "would: create branch beta", "would: create the PRIVATE repo acme/shop-tracker",
                     "would: seed acme/shop-tracker/backlog.csv", "would: PUT branch protection on beta",
                     "would: run tracker migrate", "shop-daily.facts.md (", "would: run setup-claude-routines (timer",
                     r"| GUARD_REPOS=('acme/shop|bases=beta main|branch=^feat/t(\d+)-')",
                     "guard policy with shop-daily.conf: acme/shop", "== left for you (2)", "0 check(s) would stop"):
            self.assertIn(want, r.stdout)

    def test_dry_run_on_a_missing_repo_lists_the_stops_and_exits_1(self):
        r = self.new("acme/nope", "beta", "03:04", "--dry-run")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("WOULD STOP: gh here cannot read acme/nope", r.stdout)
        self.assertIn("would: protect beta in acme/nope", r.stdout)
        self.assertIn("== left for you (2)", r.stdout)
        self.assertEqual(os.listdir(self.confs), [])

    def test_refused_protection_stops_before_any_conf(self):
        s = self.st(); s["repos"]["acme/shop"]["free_private"] = True; write(self.state, json.dumps(s))
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is NOT protected (gh: Upgrade to GitHub Pro", r.stderr)
        self.assertIn("--allow-unprotected", r.stderr)
        self.assertEqual(os.listdir(self.confs), [])
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy", "--allow-unprotected")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("== left for you (3)", r.stdout)
        self.assertIn("beta of acme/shop has no branch protection", r.stdout)

    def test_second_run_refuses_to_overwrite(self):
        self.assertEqual(self.new("acme/shop", "beta", "03:04", "--no-deploy").returncode, 0)
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already exists", r.stderr)

    def test_garbage_schedule_changes_nothing(self):
        r = self.new("acme/shop", "beta", "3:04 noon", "--no-deploy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bad schedule", r.stderr)
        self.assertEqual(self.st()["calls"], [])
        self.assertEqual(os.listdir(self.confs), [])

    def test_tracker_repo_must_differ_from_code_repo(self):
        r = self.new("acme/shop", "beta", "03:04", "--tracker-repo", "acme/shop", "--no-deploy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("different repo", r.stderr)

    def test_failed_migrate_writes_no_conf(self):
        write(f"{self.bin}/tracker", "#!/bin/sh\necho 'no write access' >&2\nexit 2\n", 0o755)
        r = self.new("acme/shop", "beta", "03:04", "--no-deploy")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("tracker migrate failed", r.stderr)
        self.assertEqual(os.listdir(self.confs), [])

    def test_calendar_string(self):
        r = self.new("acme/shop", "beta", "*-*-* 02:00:00 UTC", "--no-deploy")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('SCHEDULE="*-*-* 02:00:00 UTC"', self.conf())
        self.assertNotIn("SCHEDULE_TZ", self.conf())


class RetireVerdict(unittest.TestCase):  # T-359
    def test_the_installer_stops_the_timers_and_removes_every_file(self):
        with tempfile.TemporaryDirectory() as d:
            for f in ("routine-verdict.service", "routine-verdict@.service", "routine-verdict@.timer", "claude-routine@.timer",
                      "routine-verdict@bh.timer.d/schedule.conf", "routine-verdict@founderos-ui.timer.d/schedule.conf",
                      "claude-routine@bh.timer.d/schedule.conf"):
                write(f"{d}/units/{f}", "x\n")
            write(f"{d}/bin/routine-verdict", "x\n")
            write(f"{d}/bin/routine-daily", "x\n")
            write(f"{d}/fake/systemctl", f'#!/bin/sh\necho "$*" >>{d}/calls\n', 0o755)
            s = "set -euo pipefail\n" + extract(os.path.join(ROOT, "setup-claude-routines"), "retire_verdict") + '\nretire_verdict "$1" "$2"\n'
            for _ in range(2):  # the second install finds nothing and still succeeds
                r = subprocess.run(["bash", "-c", s, "_", f"{d}/units", f"{d}/bin"], capture_output=True, text=True,
                                   env=dict(os.environ, PATH=f"{d}/fake:" + os.environ["PATH"]))
                self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sorted(os.listdir(f"{d}/units")), ["claude-routine@.timer", "claude-routine@bh.timer.d"])
            self.assertEqual(os.listdir(f"{d}/bin"), ["routine-daily"])
            self.assertEqual(sorted(read(f"{d}/calls").splitlines()),
                             ["disable --now routine-verdict@bh.timer", "disable --now routine-verdict@founderos-ui.timer"])


class RoutinePolicyCoverage(unittest.TestCase):
    def policy(self, files):
        with tempfile.TemporaryDirectory() as d:
            for n, t in files.items():
                write(f"{d}/{n}", t)
            env = dict(os.environ, ROUTINE_CONF_DIR=d, AGENT_SETUP_ENV=f"{d}/none")
            return subprocess.run([os.path.join(ROOT, "routine-policy")], capture_output=True, text=True, env=env)

    def test_tracker_repo_without_guard_rules_is_refused(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\n"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("CODE_REPO=acme/x but no conf has a GUARD_REPOS entry", r.stderr)

    def test_guard_rules_in_another_conf_cover_it(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\n", "b.conf": "GUARD_REPOS=('acme/x|bases=beta')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repos"]["acme/x"], {"bases": ["beta"]})

    def test_prod_branch_is_a_pr_base_even_when_guard_repos_omits_it(self):
        # T-120: a conf gained PROD_BRANCH=main (T-111) but its GUARD_REPOS still said bases=beta, so token-guard refused
        # the promotion PR into main. The policy takes PROD_BRANCH as a later base; task PRs still go to the first.
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nBASE=beta\nPROD_BRANCH=main\n"
                                   "GUARD_REPOS=('acme/x|bases=beta|branch=^feat/t(\\d+)-')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repos"]["acme/x"]["bases"], ["beta", "main"])

    def test_optional_checks_are_a_list(self):
        # T-141: checks that do not block pr-automerge (a Vercel preview the git author has no seat for), comma separated
        r = self.policy({"a.conf": "GUARD_REPOS=('acme/x|bases=dev|optional=Vercel,Vercel Preview Comments')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repos"]["acme/x"]["optional"], ["Vercel", "Vercel Preview Comments"])

    def test_required_status_cannot_be_optional(self):
        r = self.policy({"a.conf": "GUARD_REPOS=('acme/x|bases=dev|status=local-ci|optional=local-ci')\n"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("optional=", r.stderr)

    def test_bad_optional_names_are_refused(self):
        for bad in ("optional=", "optional=Vercel,,x", "optional=a\"b"):
            r = self.policy({"a.conf": f"GUARD_REPOS=('acme/x|bases=dev|{bad}')\n"})
            self.assertEqual(r.returncode, 1, bad)

    def test_prod_branch_from_the_tracker_conf_reaches_rules_in_another_conf(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nPROD_BRANCH=production\n",
                         "b.conf": "GUARD_REPOS=('acme/x|bases=beta')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repos"]["acme/x"]["bases"], ["beta", "production"])

    def test_prod_branch_already_listed_or_equal_to_the_base_is_not_repeated(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nPROD_BRANCH=main\nGUARD_REPOS=('acme/x|bases=beta main')\n",
                         "b.conf": "CODE_REPO=acme/y\nPROD_BRANCH=main\nGUARD_REPOS=('acme/y|bases=main')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        repos = json.loads(r.stdout)["repos"]
        self.assertEqual(repos["acme/x"]["bases"], ["beta", "main"])
        self.assertEqual(repos["acme/y"]["bases"], ["main"])

    def test_promote_is_stored_on_the_code_repo(self):
        # T-154: token-guard and pr-automerge read the conf's PROMOTE from the policy; auto merges a green promotion
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nPROD_BRANCH=main\nPROMOTE=auto\nGUARD_REPOS=('acme/x|bases=beta')\n",
                         "b.conf": "CODE_REPO=acme/y\nPROD_BRANCH=main\nPROMOTE=tap\nGUARD_REPOS=('acme/y|bases=dev')\n",
                         "c.conf": "CODE_REPO=acme/z\nPROD_BRANCH=main\nGUARD_REPOS=('acme/z|bases=dev')\n"})
        self.assertEqual(r.returncode, 0, r.stderr)
        repos = json.loads(r.stdout)["repos"]
        self.assertEqual(repos["acme/x"]["promote"], "auto")
        self.assertEqual(repos["acme/y"]["promote"], "tap")
        self.assertNotIn("promote", repos["acme/z"])

    def test_bad_promote_is_refused(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nPROD_BRANCH=main\nPROMOTE=yes\nGUARD_REPOS=('acme/x|bases=beta')\n"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("PROMOTE", r.stderr)

    def test_bad_prod_branch_name_is_refused(self):
        r = self.policy({"a.conf": "CODE_REPO=acme/x\nPROD_BRANCH='ma in;x'\nGUARD_REPOS=('acme/x|bases=beta')\n"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("PROD_BRANCH", r.stderr)


if __name__ == "__main__":
    unittest.main()
