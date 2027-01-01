#!/usr/bin/env python3
"""staging-state (T-343): a routine report says "waits for staging (back <day time IST>)" and counts no Needs-you while the staging
box is in its scheduled off-hours; a box that is off during its on-hours is still one Needs-you line. No network, no tokens.
Usage: python3 routines/tests/test_staging_state.py"""
import os, subprocess, sys, tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "staging-state"
T = Path(tempfile.mkdtemp(prefix="staging-state-test-"))
fails = 0


def run(now, health, *extra, env=None):
    e = dict(os.environ, STAGING_STATE_NOW=now)
    e.pop("STAGING_HOURS", None)
    e.update(env or {})
    r = subprocess.run([sys.executable, str(BIN), "--health", health, *extra], capture_output=True, text=True, env=e)
    return r.returncode, r.stdout.strip()


def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    fails += not cond


# Sat 2026-12-26 10:00 IST = 04:30Z
rc, out = run("2026-12-26T04:30:00+00:00", "down")
check("saturday off-hours: waits, back Mon 09:00 IST", out == "waits for staging (back Mon 09:00 IST)" and rc == 0, out)
check("saturday off-hours: no Needs-you", "Needs you" not in out and "start the staging server" not in out, out)
# Tue 2026-12-22 20:00 IST = 14:30Z: after close, back next day
rc, out = run("2026-12-22T14:30:00+00:00", "down")
check("weekday evening: back Wed 09:00 IST", out == "waits for staging (back Wed 09:00 IST)", out)
# Fri evening -> Mon
rc, out = run("2026-12-25T14:30:00+00:00", "down")
check("friday evening: back Mon 09:00 IST", out == "waits for staging (back Mon 09:00 IST)", out)
# Tue 2026-12-22 06:00 IST = 00:30Z: before open, back same day
rc, out = run("2026-12-22T00:30:00+00:00", "down")
check("weekday early: back Tue 09:00 IST", out == "waits for staging (back Tue 09:00 IST)", out)
# Tue 11:00 IST = 05:30Z, on-hours
rc, out = run("2026-12-22T05:30:00+00:00", "down")
check("on-hours, health failing: one Needs-you line", out.count("Needs you: 1") == 1 and len(out.splitlines()) == 1 and rc == 1, f"{rc} {out}")
rc, out = run("2026-12-22T05:30:00+00:00", "up")
check("on-hours, healthy: staging up, no Needs-you", out == "staging up" and rc == 0, out)
# one config value
rc, out = run("2026-12-26T04:30:00+00:00", "down", env={"STAGING_HOURS": "Mon-Sun 09:00-18:00 Asia/Kolkata"})
check("config value Mon-Sun: Saturday is on-hours", "Needs you: 1" in out and rc == 1, out)
conf = T / "oplify-api.conf"
conf.write_text('REPO=x\nSTAGING_HOURS="Mon-Fri 10:00-12:00 Asia/Kolkata"\n')
rc, out = run("2026-12-22T05:30:00+00:00", "down", "--conf", str(conf))
check("conf file STAGING_HOURS is read", "Needs you: 1" in out, out)
rc, out = run("2026-12-22T08:00:00+00:00", "down", "--conf", str(conf))
check("conf hours: 13:30 IST is off-hours", out == "waits for staging (back Wed 10:00 IST)", out)
rc, out = run("2026-12-22T05:30:00+00:00", "down", env={"STAGING_HOURS": "garbage"})
check("unreadable hours: reported (fail open), exit 1", "Needs you: 1" in out and rc == 1, f"{rc} {out}")
rc, out = run("2026-12-22T17:30:00+00:00", "down", env={"STAGING_HOURS": "Mon-Fri 20:00-08:00 Asia/Kolkata"})
check("overnight window is unreadable: fail open, reported", "Needs you: 1" in out and rc == 1, f"{rc} {out}")
conf.write_text('STAGING_HOURS="Mon-Sun 09:00-18:00 Asia/Kolkata"  # weekends approved\n')
rc, out = run("2026-12-26T04:30:00+00:00", "down", "--conf", str(conf))
check("trailing comment in conf still read", "Needs you: 1" in out, out)
e = dict(os.environ, STAGING_STATE_NOW="2026-12-22T05:30:00+00:00"); e.pop("STAGING_HOURS", None)
r = subprocess.run([sys.executable, str(BIN), "--conf", str(conf), "--health"], capture_output=True, text=True, env=e)
check("flag without value: a line, no traceback", "Traceback" not in r.stderr and r.stdout.strip() != "", r.stderr[-200:])
conf.write_text('CI_HOURS="Mon-Fri 09:00-20:00 Asia/Kolkata"\n')
rc, out = run("2026-12-22T13:30:00+00:00", "down", "--conf", str(conf))
check("conf CI_HOURS is the hours: Tue 19:00 IST, box down, reported", "Needs you: 1" in out and rc == 1, f"{rc} {out}")
rc, out = run("2026-12-22T15:30:00+00:00", "down", "--conf", str(conf))
check("conf CI_HOURS: Tue 21:00 IST waits", out == "waits for staging (back Wed 09:00 IST)", out)
rc, out = run("2026-12-22T13:30:00+00:00", "down", "--hours", "Mon-Fri 09:00-18:00 Asia/Kolkata")
check("--hours overrides", out == "waits for staging (back Wed 09:00 IST)", out)
sys.exit(1 if fails else 0)
