#!/usr/bin/env python3
"""routine-promote against a temp bare repo and a fake gh: no-op, new PR body, reuse, conflict, timer. No network, no tokens.
Usage: python3 routines/tests/test_routine_promote.py"""
import atexit, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "routine-promote"
CACHE = Path.home() / ".cache" / "routine-promote-test"   # not /tmp: that is a small RAM disk
CACHE.mkdir(parents=True, exist_ok=True)
for old in CACHE.iterdir():   # left by a killed run
    if time.time() - old.stat().st_mtime > 3600:
        shutil.rmtree(old, ignore_errors=True)
T = Path(tempfile.mkdtemp(dir=CACHE))
atexit.register(shutil.rmtree, T, True)
fails = 0


def sh(cmd, cwd=None, env=None, check=True):
    e = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", **(env or {})}
    r = subprocess.run(cmd, shell=True, cwd=cwd, env=e, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"setup failed: {cmd}\n{r.stdout}{r.stderr}")
    return r


def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"\n{detail}"))
    fails += not cond


# origin: main (prod) and beta (integration); clone at work/app
origin, work, fake, confs, bindir = T / "origin.git", T / "work", T / "fake", T / "confs", T / "bin"
for d in (work, fake, confs, bindir, fake / "views"):
    d.mkdir(parents=True, exist_ok=True)
sh(f"git init -q --bare -b main {origin}")
seed = T / "seed"
sh(f"git clone -q {origin} {seed}")
sh("echo base > a.txt && git add a.txt && git commit -qm init && git push -q origin HEAD:main && git push -q origin HEAD:beta", seed)
sh(f"git clone -q {origin} {work}/app")


def land(pr, fname, content, subject):   # a squash-merged PR on beta
    sh(f"git fetch -q origin && git checkout -q -B beta origin/beta && echo {content} > {fname} && git add {fname} "
       f"&& git commit -qm '{subject} (#{pr})' && git push -q origin beta", seed)


fake_gh = bindir / "gh"
fake_gh.write_text(f"""#!/usr/bin/env python3
import json, sys, os
F = {str(fake)!r}
a = sys.argv[1:]
open(F + "/calls", "a").write(" ".join(a) + "\\n")
def arg(k):
    return a[a.index(k) + 1] if k in a else None
if a[:2] == ["pr", "list"]:
    print(open(F + "/prs.json").read() if os.path.exists(F + "/prs.json") else "[]")
elif a[:1] == ["api"] and "/statuses" in a[1]:
    if os.path.exists(F + "/statuses-fail"):
        sys.exit(1)
    f = F + "/statuses-" + a[1].split("/commits/")[1].split("/")[0]
    print(open(f).read() if os.path.exists(f) else "[]")
elif a[:2] == ["pr", "view"]:
    print(open(F + "/views/" + a[2] + ".json").read())
elif a[:2] == ["pr", "create"]:
    open(F + "/create-body", "w").write(open(arg("--body-file")).read()); open(F + "/create-args", "w").write(" ".join(a))
    print("https://github.com/acme/app/pull/77")
elif a[:2] == ["pr", "edit"]:
    open(F + "/edit-body", "w").write(open(arg("--body-file")).read())
else:
    sys.exit("fake gh: " + " ".join(a))
""")
fake_gh.chmod(0o755)
for n, tool in (("pr-watch", 'echo "$*" >>"$FAKE/prwatch"; [ "$1" != has ] || exit 1'),
                ("claude-notify", 'echo "$*" >>"$FAKE/notify"'),
                ("bh-ci", 'echo "$*" >>"$FAKE/bhci"'),
                ("routine-switch", 'echo "${FAKE_RUNNER:-claude}"')):
    p = bindir / n
    p.write_text(f"#!/bin/bash\n{tool}\n")
    p.chmod(0o755)
(confs / "app.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\n")
(confs / "same.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=main\nPROD_BRANCH=main\nPROMOTE=auto\n")
ENV = {"ROUTINE_PROMOTE_CONF_DIR": str(confs), "ROUTINE_PROMOTE_WORK": str(work), "GH_BIN": str(fake_gh), "FAKE": str(fake),
       "ROUTINE_PROMOTE_PR_WATCH": str(bindir / "pr-watch"), "ROUTINE_PROMOTE_NOTIFY": str(bindir / "claude-notify"),
       "ROUTINE_SWITCH_BIN": str(bindir / "routine-switch"), "ROUTINE_PROMOTE_BH_CI": str(bindir / "bh-ci"), "ROUTINE_PROMOTE_STATE": str(T / "state"),
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def promote(*args, extra=None):
    return subprocess.run([sys.executable, str(BIN), *args], capture_output=True, text=True, env={**os.environ, **ENV, **(extra or {})})


def view(n, title, body):
    (fake / "views" / f"{n}.json").write_text(json.dumps({"number": n, "title": title, "url": f"https://github.com/acme/app/pull/{n}", "body": body}))


def remote_head(branch):
    return sh(f"git rev-parse {branch}", origin, check=False).stdout.strip()


# 1. no-op: beta == main
r = promote("app")
check("nothing to promote exits 0", r.returncode == 0 and "nothing to promote" in r.stdout, r.stdout + r.stderr)
check("no-op opens nothing", not (fake / "create-args").exists())
r = promote("same")
check("BASE == PROD_BRANCH exits 0", r.returncode == 0 and "nothing to promote" in r.stdout, r.stdout + r.stderr)

# 2. new PR: body lists merged PRs and their Left / NOT VERIFIED lines
land(11, "b.txt", "one", "feat: first thing")
land(12, "c.txt", "two", "fix: second thing")
view(15, "docs", "## Not verified\n- None.\nLeft join on bookings fixed")
view(11, "feat: first thing", "## Not verified\n- NOT VERIFIED: prod rows after deploy\nLeft: the admin screen\nother prose\n## Notes\nplain note\n- row 2: NOT VERIFIED — needs deploy")
(confs / "app.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\nGUARD_REPOS=('acme/app|bases=beta|runner=bh-ci')\n")
view(12, "fix: second thing", "## What changed\nsomething\n")
r = promote("app")
body = (fake / "create-body").read_text() if (fake / "create-body").exists() else ""
args = (fake / "create-args").read_text() if (fake / "create-args").exists() else ""
check("new PR: prints the URL, exits 0", r.returncode == 0 and r.stdout.strip().endswith("https://github.com/acme/app/pull/77"), r.stdout + r.stderr)
check("new PR: base main, chore/promote- head", "--base main" in args and "--head chore/promote-" in args, args)
check("new PR: body lists both merged PRs", "#11" in body and "#12" in body and "feat: first thing" in body, body)
check("new PR: body carries Left and NOT VERIFIED lines", "Left: the admin screen" in body and "NOT VERIFIED: prod rows after deploy" in body and "needs deploy" in body and "plain note" not in body, body)
time.sleep(0.5)
check("new PR: bh-ci started on the PR (runner=bh-ci conf)", (fake / "bhci").exists() and (fake / "bhci").read_text().strip() == "77")
check("new PR: no leftover local branch or scratch in the clone", sh("git branch --list 'routine-promote*'", work / "app").stdout.strip() == "" and not list((work / "app" / ".git").glob("routine-promote-*")))
check("new PR: no false Left or None lines", "None." not in body and "join on bookings" not in body, body)
check("new PR: body has the required headings", all(h in body for h in ("What changed", "How it was verified", "Not verified")), body)
head = sh("git for-each-ref --format='%(refname:short)' refs/heads/chore", origin).stdout.split()
check("new PR: promote branch pushed with a merge commit", len(head) == 1 and sh(f"git rev-list --merges --count main..{head[0]}", origin).stdout.strip() == "1", str(head))
check("new PR: promote branch holds beta", sh(f"git merge-base --is-ancestor beta {head[0]}", origin, check=False).returncode == 0)
(fake / "calls").write_text("")

# 3. reuse: open promote PR, a new PR lands on beta: same PR, branch updated, body rewritten, no create
branch = head[0]
(fake / "prs.json").write_text(json.dumps([{"number": 77, "headRefName": branch, "url": "https://github.com/acme/app/pull/77", "body": "old\n<!-- promo-reviewed sha=deadbeef -->"}]))
land(13, "d.txt", "three", "feat: third thing")
view(13, "feat: third thing", "Left: nothing big")
(fake / "create-args").unlink()
r = promote("app")
check("reuse: prints the same URL, exits 0", r.returncode == 0 and r.stdout.strip().endswith("/pull/77"), r.stdout + r.stderr)
check("reuse: no second PR", not (fake / "create-args").exists())
check("reuse: branch got the new commit", sh(f"git merge-base --is-ancestor beta {branch}", origin, check=False).returncode == 0)
edited = (fake / "edit-body").read_text() if (fake / "edit-body").exists() else ""
check("reuse: body rewritten with all three PRs", all(x in edited for x in ("#11", "#12", "#13")) and "Left: nothing big" in edited, edited)
check("reuse: stale promo-reviewed marker dropped", "promo-reviewed" not in edited, edited)
nci = len((fake / "bhci").read_text().splitlines())
r = promote("app")
check("reuse on an unchanged head does not rerun bh-ci", len((fake / "bhci").read_text().splitlines()) == nci)
check("reuse again is stable", r.returncode == 0 and r.stdout.strip().endswith("/pull/77"), r.stdout + r.stderr)

# 4. conflict: main and beta change the same file
sh("git fetch -q origin && git checkout -q -B main origin/main && echo prod > a.txt && git commit -qam 'hotfix on main' && git push -q origin main", seed)
sh("git fetch -q origin && git checkout -q -B beta origin/beta && echo beta > a.txt && git commit -qam 'beta edit (#14)' && git push -q origin beta", seed)
view(14, "beta edit", "")
(fake / "prs.json").write_text("[]")
(fake / "create-args").unlink(missing_ok=True)
before = sh("git for-each-ref refs/heads/chore", origin).stdout
r = promote("app")
check("conflict exits 3", r.returncode == 3 and "conflict" in (r.stdout + r.stderr).lower(), f"{r.returncode} {r.stdout}{r.stderr}")
check("conflict opens no PR and pushes nothing", not (fake / "create-args").exists())
check("conflict pushed no new branch", sh("git for-each-ref refs/heads/chore", origin).stdout == before)
st = sh("git status --porcelain", work / "app").stdout
check("conflict leaves the clone clean", st == "", st)
wl = sh("git worktree list", work / "app").stdout.strip().splitlines()
check("conflict leaves no stray worktree", len(wl) == 1, "\n".join(wl))

# 5. timer: only build-task lanes with BASE != PROD_BRANCH; auto -> pr-watch add, tap -> one notify
sh("git fetch -q origin && git checkout -q -B beta origin/beta && git merge -q -s ours origin/main -m 'sync' && git push -q origin beta", seed)
(fake / "calls").write_text("")
(fake / "create-args").unlink(missing_ok=True)
r = promote("--timer", extra={"FAKE_RUNNER": "claude"})
check("timer skips a lane whose runner is claude", r.returncode == 0 and not (fake / "create-args").exists(), r.stdout + r.stderr)
r = promote("--timer", extra={"FAKE_RUNNER": "build-task"})
pw = (fake / "prwatch").read_text() if (fake / "prwatch").exists() else ""
check("timer opens the PR for a build-task lane", r.returncode == 0 and (fake / "create-args").exists(), r.stdout + r.stderr)
check("timer, PROMOTE=auto: pr-watch add --then promote", "add 77 -R acme/app --then promote" in pw, pw)
(confs / "app.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=tap\n")
(fake / "prwatch").unlink(missing_ok=True)
(fake / "create-args").unlink(missing_ok=True)
(fake / "prs.json").write_text("[]")
r = promote("--timer", extra={"FAKE_RUNNER": "build-task"})
nt = (fake / "notify").read_text() if (fake / "notify").exists() else ""
check("timer, PROMOTE=tap: one notify with the URL, no pr-watch", "--kind digest" in nt and "pull/77" in nt and len(nt.splitlines()) == 1 and not (fake / "prwatch").exists(), nt)

# 6. timer, standing conflict: one alert (kind alert) per pair of heads, not one per run
sh("git fetch -q origin && git checkout -q -B main origin/main && echo p2 > a.txt && git commit -qam 'hotfix 2' && git push -q origin main", seed)
sh("git fetch -q origin && git checkout -q -B beta origin/beta && echo b2 > a.txt && git commit -qam 'beta edit 2 (#16)' && git push -q origin beta", seed)
view(16, "beta edit 2", "")
(fake / "notify").unlink(missing_ok=True)
r1 = promote("--timer", extra={"FAKE_RUNNER": "build-task"})
r2 = promote("--timer", extra={"FAKE_RUNNER": "build-task"})
nt = (fake / "notify").read_text() if (fake / "notify").exists() else ""
check("timer conflict exits 3 and sends one alert", r1.returncode == 3 and r2.returncode == 3 and nt.count("--kind alert") == 1 and len(nt.splitlines()) == 1, nt)

# 7. non-conflict merge failure (e.g. missing git identity) must not be misclassified as a merge conflict (exit 3)
sh("git fetch -q origin && git checkout -q -B beta origin/beta && git merge -q -s ours origin/main -m 'sync2' && git push -q origin beta", seed)
land(17, "e.txt", "five", "feat: fifth thing")
view(17, "feat: fifth thing", "")
(fake / "prs.json").write_text("[]")
(fake / "create-args").unlink(missing_ok=True)
empty_home = T / "empty-home"
empty_home.mkdir(exist_ok=True)
no_id_env = {k: v for k, v in {**os.environ, **ENV}.items() if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}
no_id_env.update({"HOME": str(empty_home), "XDG_CONFIG_HOME": str(empty_home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
r = subprocess.run([sys.executable, str(BIN), "app"], capture_output=True, text=True, env=no_id_env)
check("non-conflict merge error exits 1, not 3", r.returncode == 1 and "merge conflict" not in (r.stdout + r.stderr).lower(), f"{r.returncode} {r.stdout}{r.stderr}")

# 8. start_ci without user systemd manager (no XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS):
#    must invoke bh-ci directly (not systemd-run --user) and log its output under ROUTINE_PROMOTE_STATE
(confs / "app.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\nGUARD_REPOS=('acme/app|bases=beta|runner=bh-ci')\n")
(fake / "prs.json").write_text("[]")
(fake / "create-args").unlink(missing_ok=True)
ci_bin = T / "ci-bin"
ci_bin.mkdir(exist_ok=True)
(ci_bin / "systemd-run").write_text("#!/bin/sh\necho \"$*\" >>\"$FAKE/systemd-run\"\necho \"Failed to connect to user scope bus\" >&2\nexit 1\n")
(ci_bin / "systemd-run").chmod(0o755)
(ci_bin / "bh-ci").write_text("#!/bin/sh\necho \"$*\" >>\"$FAKE/bhci-direct\"\necho \"bh-ci-log-line:$1\"\n")
(ci_bin / "bh-ci").chmod(0o755)
ci_state = T / "ci-state"
ci_env = {k: v for k, v in {**os.environ, **ENV}.items() if k not in ("ROUTINE_PROMOTE_BH_CI", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
ci_env["PATH"] = f"{ci_bin}:{ci_env.get('PATH', '')}"
ci_env["ROUTINE_PROMOTE_STATE"] = str(ci_state)
r = subprocess.run([sys.executable, str(BIN), "app"], capture_output=True, text=True, env=ci_env)
deadline = time.time() + 5
while time.time() < deadline and not (fake / "bhci-direct").exists():
    time.sleep(0.05)
ci_logs = list(ci_state.glob("*77*.log")) if ci_state.exists() else []
ci_log_text = ci_logs[0].read_text() if ci_logs else ""
check("start_ci runs bh-ci directly without systemd-run --user", r.returncode == 0 and (fake / "bhci-direct").exists() and (fake / "bhci-direct").read_text().strip() == "77" and not (fake / "systemd-run").exists(),
      f"rc={r.returncode} direct={((fake / 'bhci-direct').exists())} sr={((fake / 'systemd-run').exists())} out={r.stdout}{r.stderr}")
check("start_ci logs bh-ci output under state dir", "bh-ci-log-line:77" in ci_log_text, f"logs={ci_logs} text={ci_log_text!r}")
unit = (BIN.resolve().parent.parent / "systemd" / "routine-promote.service").read_text()
check("routine-promote.service sets KillMode=process", "KillMode=process" in unit, unit)

# 9. T-227: a release-approved promotion head is not moved; an unreviewed, rejected or red one is updated as before
(confs / "app.conf").write_text("REPO=app\nCODE_REPO=acme/app\nBASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\n")
(confs / "routines.env").write_text('RELEASE_REVIEW="acme/other acme/app"\n')
branch = sh("git for-each-ref --sort=-creatordate --format='%(refname:short)' refs/heads/chore", origin).stdout.split()[0]
(fake / "prs.json").write_text(json.dumps([{"number": 77, "headRefName": branch, "url": "https://github.com/acme/app/pull/77", "body": "old"}]))
n = [20]


def held(state, checks=(), merge="CLEAN", api_fails=False):
    """Land one more commit on beta and promote with this routine/release state on the current head; True when the head stayed."""
    n[0] += 1
    land(n[0], f"r{n[0]}.txt", "x", f"feat: {n[0]}")
    view(n[0], "t", "")
    head = remote_head(branch)
    rows = [{"id": 1, "context": "routine/release", "state": state, "created_at": "2026-12-26T18:00:00Z"}] if state else []
    (fake / f"statuses-{head}").write_text(json.dumps(rows))
    (fake / "views" / "77.json").write_text(json.dumps({"statusCheckRollup": list(checks), "mergeStateStatus": merge}))
    (fake / "edit-body").unlink(missing_ok=True)
    (fake / "statuses-fail").write_text("") if api_fails else (fake / "statuses-fail").unlink(missing_ok=True)
    r = promote("app")
    assert r.returncode == 0 and r.stdout.strip().endswith("/pull/77"), r.stdout + r.stderr
    return remote_head(branch) == head and not (fake / "edit-body").exists()


check("release approved head: base not merged in, body not rewritten", held("success", [{"context": "routine/release", "state": "SUCCESS"}]))
check("unreviewed head: updated as before", not held(None))
check("rejected head: updated as before", not held("failure"))
check("approved head with a red check: updated", not held("success", [{"name": "test", "conclusion": "FAILURE"}]))
check("approved head that conflicts with prod: updated", not held("success", merge="DIRTY"))
check("approved head behind prod under strict protection (it could never merge): updated", not held("success", merge="BEHIND"))
check("statuses unreadable: updated", not held("success", api_fails=True))
(confs / "routines.env").write_text('RELEASE_REVIEW="acme/app-two"\n')
check("repo not listed: updated", not held("success"))
(confs / "routines.env").unlink()
check("no routines.env: updated", not held("success"))

print(f"{fails} failed" if fails else "all ok")
sys.exit(1 if fails else 0)
