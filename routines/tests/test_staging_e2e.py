#!/usr/bin/env python3
"""staging-e2e (T-329) against a fake gh and a fake claude-notify: window, nothing waiting, start + pass, fail, reuse, timer slots.
No network, no tokens. Usage: python3 routines/tests/test_staging_e2e.py"""
import datetime, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin" / "staging-e2e"
TIMER = ROOT / "systemd" / "staging-e2e.timer"
T = Path(tempfile.mkdtemp(prefix="staging-e2e-test-"))
fails = 0

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE"]
a = sys.argv[1:]
open(d + "/calls", "a").write(" ".join(a) + "\n")
def rd(n, default=""):
    try: return open(d + "/" + n).read()
    except OSError: return default
if a[0] == "api" and "/compare/" in a[1]:
    repo = a[1].split("/compare/")[0].split("repos/")[1]
    print(rd("ahead-" + repo.split("/")[1], "0")); sys.exit(0)
if a[0] == "api" and "/branches/" in a[1]:
    print(rd("head", "aaaa")); sys.exit(0)
if a[0] == "workflow":
    open(d + "/started", "w").write("1"); sys.exit(0)
if a[0] == "run":
    runs = json.loads(rd("runs", "[]"))
    if os.path.exists(d + "/started") and not any(r["databaseId"] == 99 for r in runs):
        runs.insert(0, {"databaseId": 99, "status": "completed", "conclusion": rd("result", "success").strip(),
                        "url": "https://ci/99", "headSha": rd("head", "aaaa"), "headBranch": "beta"})
    print(json.dumps(runs)); sys.exit(0)
sys.exit(1)
'''
FAKE_NOTIFY = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$FAKE/notified"\n'


def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"\n{detail}"))
    fails += not cond


(T / "gh").write_text(FAKE_GH)
(T / "notify").write_text(FAKE_NOTIFY)
for f in ("gh", "notify"):
    (T / f).chmod(0o755)


_n = [0]


def world(**files):
    _n[0] += 1
    w = T / f"w-{_n[0]}"
    w.mkdir()
    for k, v in files.items():
        (w / (k.replace("_", "-") if k.startswith("ahead_") else k)).write_text(v)
    return w


def run(w, now, *args):
    env = {**os.environ, "FAKE": str(w), "GH_BIN": str(T / "gh"), "STAGING_E2E_NOTIFY": str(T / "notify"),
           "STAGING_E2E_NOW": now, "STAGING_E2E_POLL_SEC": "0"}
    r = subprocess.run([sys.executable, str(BIN), *args], env=env, capture_output=True, text=True)
    calls = (w / "calls").read_text() if (w / "calls").exists() else ""
    notified = (w / "notified").read_text() if (w / "notified").exists() else ""
    return r, calls, notified


MON_10_30 = "2026-12-28T10:30:00+05:30"
SAT_11 = "2026-12-26T11:00:00+05:30"
FRI_21 = "2026-12-25T21:09:00+05:30"
MON_05 = "2026-12-28T05:51:00+05:30"

# 1. outside staging hours (the reports of 25-26 Dec): no gh call at all, exit 0
for label, now in (("Friday 21:09", FRI_21), ("Saturday 11:00", SAT_11), ("Monday 05:51", MON_05)):
    w = world(ahead_oplify_messaging_api="3")
    r, calls, notified = run(w, now)
    check(f"{label}: nothing started, no gh call", r.returncode == 0 and "outside staging hours" in r.stdout and calls == "" and notified == "", r.stdout + r.stderr + calls)

# 2. inside hours, beta not ahead of production anywhere: nothing starts
w = world()
r, calls, notified = run(w, MON_10_30)
check("nothing waiting: no run started", r.returncode == 0 and "nothing waiting" in r.stdout and "workflow run" not in calls, r.stdout + calls)

# 3. inside hours, code waiting: starts the workflow on beta, waits, reports passed through notify
w = world(ahead_oplify_messaging_api="2", head="abc123")
r, calls, notified = run(w, MON_10_30)
check("code waiting: Staging E2E dispatched on beta of the app repo",
      "workflow run Staging E2E -R OplifyMessage/oplify-messaging-app --ref beta" in calls, calls)
check("passed: one 'Staging test: passed <url>' line, notified, exit 0",
      r.returncode == 0 and r.stdout.strip().endswith("Staging test: passed https://ci/99") and notified.strip() == "Staging test: passed https://ci/99", r.stdout + notified)

# 4. a real failure is reported as failed with exit 1
w = world(ahead_oplify_messaging_app="1", head="abc123", result="failure")
r, calls, notified = run(w, MON_10_30)
check("failure: 'Staging test: failed <url>', exit 1", r.returncode == 1 and "Staging test: failed https://ci/99" in notified, r.stdout + notified)

# 5. a finished run on the current beta head is reused, not started again (the 14:30 slot after a 10:30 pass)
done = [{"databaseId": 50, "status": "completed", "conclusion": "success", "url": "https://ci/50", "headSha": "abc123", "headBranch": "beta"}]
w = world(ahead_oplify_messaging_api="1", head="abc123", runs=json.dumps(done))
r, calls, notified = run(w, "2026-12-28T14:30:00+05:30")
check("same beta head already tested: no second dispatch, still reports", "workflow run" not in calls and "Staging test: passed https://ci/50" in notified, calls + notified)

# 6. a run on an older head does not count: new code is tested again
w = world(ahead_oplify_messaging_api="1", head="newhead", runs=json.dumps(done))
r, calls, notified = run(w, MON_10_30)
check("new beta head: dispatched again", "workflow run" in calls, calls)

# 7. gh unreadable: reported as not finished, exit 2, never as passed
w = world(ahead_oplify_messaging_api="1")
env_bad = {**os.environ, "FAKE": str(w), "GH_BIN": "/nonexistent/gh", "STAGING_E2E_NOTIFY": str(T / "notify"), "STAGING_E2E_NOW": MON_10_30}
r = subprocess.run([sys.executable, str(BIN)], env=env_bad, capture_output=True, text=True)
check("gh missing: 'Staging test: not finished', exit 2", r.returncode == 2 and "Staging test: not finished" in r.stdout and "passed" not in r.stdout, r.stdout + r.stderr)

# 8. --dry-run starts nothing
w = world(ahead_oplify_messaging_api="1", head="abc123")
r, calls, notified = run(w, MON_10_30, "--dry-run")
check("--dry-run: would start, dispatches nothing", "would start" in r.stdout and "workflow run" not in calls and notified == "", r.stdout + calls)

# 9. the schedule: every timer slot is a weekday inside the staging window, and every weekday has one
timer = TIMER.read_text()
slots = re.findall(r"^OnCalendar=(\S+) \*-\*-\* (\d\d):(\d\d):\d\d (\S+)$", timer, re.M)
check("timer has at least one OnCalendar slot", len(slots) >= 1, timer)
mon_fri_ok = all(days == "Mon..Fri" for days, *_ in slots)
check("timer slots run Mon..Fri only", mon_fri_ok, timer)
inside = True
for days, hh, mm, tz in slots:
    local = datetime.datetime(2026, 12, 28, int(hh), int(mm), tzinfo=ZoneInfo(tz))   # a Monday
    r = subprocess.run([sys.executable, str(BIN)], env={**os.environ, "STAGING_E2E_NOW": local.isoformat(), "GH_BIN": "/nonexistent/gh",
                       "STAGING_E2E_NOTIFY": str(T / "notify")}, capture_output=True, text=True)
    inside &= "outside staging hours" not in r.stdout   # it got past the window check (then gh is missing: exit 2)
check("every timer slot is inside Mon-Fri 09:00-18:00 Asia/Kolkata", inside and all(tz == "Asia/Kolkata" for *_, tz in slots), timer)
# 10. a manual run on another ref with the same sha is not the beta result
other = [{"databaseId": 51, "status": "completed", "conclusion": "failure", "url": "https://ci/51", "headSha": "abc123", "headBranch": "feat/x"}]
w = world(ahead_oplify_messaging_api="1", head="abc123", runs=json.dumps(other))
r, calls, notified = run(w, MON_10_30)
check("run on another ref is ignored: beta is dispatched and reported", "workflow run" in calls and "passed https://ci/99" in notified, calls + notified)
# 11. the installer arms the timer
inst = (ROOT.parent / "setup-claude-routines").read_text()
check("setup-claude-routines arms staging-e2e.timer", re.search(r"^for t in .*\bstaging-e2e\b.*; do arm ", inst, re.M) is not None)
svc = (ROOT / "systemd" / "staging-e2e.service").read_text()
check("service treats exit 1 (failed test) and 2 (not finished) as reported, not retried", "SuccessExitStatus=1 2" in svc, svc)

print("FAILED" if fails else "all ok")
sys.exit(1 if fails else 0)
