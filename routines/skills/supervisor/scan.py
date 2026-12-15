#!/usr/bin/env python3
"""supervisor scan (2026-12-07): read-only health facts for every routine repo, as JSON or a draft Telegram message.

  scan.py            JSON facts (routines, timers, accounts, stale claims, PRs, red CI)
  scan.py --message  the draft message: sections Ready / Needs your decision / Broken, at most 15 lines,
                     one line when everything is green

Reads only: systemctl, journalctl -t claude-routine, `tracker projects|list`, `gh pr list`. Writes nothing.
The supervisor skill (SKILL.md next to this) applies the reversible fixes and sends the message.
"""
import json, os, re, shlex, subprocess, sys, datetime as dt

NOW = dt.datetime.now(dt.timezone.utc)
CONF = os.environ.get("ROUTINE_CONF_DIR", "/etc/claude-routines")
HELPER_TIMERS = ["routine-sweep", "pr-automerge", "claude-agent-fetch", "claude-wip-sweep",
                 "claude-session-reaper", "claude-clutter-clean", "claude-remote-update"]
GUARD = os.environ.get("SUPERVISOR_GUARD", "/opt/agent-rules/hooks/token-guard.py")   # pr-automerge's body check
STALE_H = float(os.environ.get("SUPERVISOR_STALE_HOURS", "6"))     # the tracker lease
DIFF_MAX = int(os.environ.get("SUPERVISOR_DIFF_MAX", "400"))   # drift: a builder PR bigger than this left its card
PR_AGE_H = float(os.environ.get("SUPERVISOR_PR_AGE_HOURS", "24"))
BLOCKED_H = float(os.environ.get("SUPERVISOR_BLOCKED_HOURS", "24"))   # a Blocked row older than this is listed
# A red check we cannot fix from here: the commit author has no seat on the Vercel team (Vercel previews).
KNOWN_RED = [("Vercel", "must have access to the project", "Vercel preview: git author has no Vercel seat")]


def sh(*cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except Exception as e:  # a missing tool is a fact, not a crash
        return 127, str(e)


def hours_since(ts):
    if not ts:
        return None
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return (NOW - t).total_seconds() / 3600


def unit_show(unit, *props):
    _, out = sh("systemctl", "show", unit, "-p", ",".join(props))
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def routines():
    rows = []
    for f in sorted(os.listdir(CONF)) if os.path.isdir(CONF) else []:
        if not f.endswith(".conf"):
            continue
        name = f[:-5]
        try:
            paused = re.search(r"^PAUSED=1", open(os.path.join(CONF, f)).read(), re.M) is not None
        except OSError:
            paused = False
        if paused:
            continue
        t = unit_show(f"claude-routine@{name}.timer", "ActiveState", "LastTriggerUSec", "NextElapseUSecRealtime")
        s = unit_show(f"claude-routine@{name}.service", "Result")
        rows.append({"name": name, "timer": t.get("ActiveState"), "last": t.get("LastTriggerUSec", ""),
                     "result": s.get("Result")})
    return rows


def helpers():
    bad = []
    for h in HELPER_TIMERS:
        t = unit_show(f"{h}.timer", "ActiveState")
        s = unit_show(f"{h}.service", "Result")
        if t.get("ActiveState") not in ("active", None) or s.get("Result") not in ("success", None, ""):
            bad.append({"name": h, "timer": t.get("ActiveState"), "result": s.get("Result")})
    return bad


def journal(since="24 hours ago"):
    """Runs that did not start and accounts the runner skipped, from the runner's own journal lines."""
    _, out = sh("journalctl", "-t", "claude-routine", "--since", since, "--no-pager", "-o", "cat")
    notstarted = sorted({m.group(1) for m in re.finditer(r"^(\S+) did not start", out, re.M)})
    started = sorted({m.group(1) for m in re.finditer(r"^(\S+): started on", out, re.M)})
    acct = {}
    for m in re.finditer(r"skip (\S+): (login expired|subscription unusable|out of usage|no usable answer)", out):
        acct.setdefault(m.group(1), {}).setdefault(m.group(2), 0)
        acct[m.group(1)][m.group(2)] += 1
    return {"since": since, "not_started": [n for n in notstarted if n not in started], "started": started, "accounts": acct}


def projects():
    _, out = sh("tracker", "projects")
    ps = []
    for l in out.splitlines():
        c = [x.strip() for x in l.split("|")]
        if len(c) >= 4:
            ps.append({"project": c[0], "repo": c[1], "base": c[2], "paused": len(c) > 4 and c[4] == "paused"})
    return ps


def stale_claims(ps):
    out = []
    for p in ps:
        rc, js = sh("tracker", "list", "--open", "--json", "--project", p["project"])
        if rc:
            out.append({"project": p["project"], "error": "tracker list failed"})
            continue
        rows = json.loads(js or "[]")
        rows = rows if isinstance(rows, list) else rows.get("rows", [])
        for r in rows:
            age = hours_since(r.get("updated"))
            if r.get("status") in ("Claimed", "In progress") and not r.get("pr") and age is not None and age > STALE_H:
                out.append({"project": p["project"], "task": r["task"], "status": r["status"], "branch": r.get("branch"),
                            "holder_env": r.get("environment"), "hours": round(age, 1), "title": r.get("title", "")[:60]})
            # T-108: a Blocked row nobody looked at for a day (2026-12-09: rows sat Blocked for days after their blocker closed)
            since = hours_since(r.get("asked"))
            since = age if since is None else since
            if r.get("status") == "Blocked" and since is not None and since > BLOCKED_H:
                out.append({"project": p["project"], "task": r["task"], "blocked": True, "hours": round(since, 1),
                            "blocker": " ".join((r.get("blocker") or "no blocker written").split())[:100]})
    return out


def prs(ps):
    repos = sorted({p["repo"] for p in ps})
    extra = os.environ.get("SUPERVISOR_EXTRA_REPOS", "").split()
    res = []
    for repo in repos + [r for r in extra if r not in repos]:
        rc, js = sh("gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "100", "--json",
                    "number,title,isDraft,createdAt,additions,deletions,baseRefName,headRefName,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup,url,body")
        if rc:
            res.append({"repo": repo, "error": "gh pr list failed"})
            continue
        for p in json.loads(js or "[]"):
            checks = p.pop("statusCheckRollup") or []
            red = [c.get("name") or c.get("context") for c in checks
                   if (c.get("conclusion") or c.get("state")) in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED")]
            pending = [c for c in checks if (c.get("status") or "") in ("IN_PROGRESS", "QUEUED", "PENDING")]
            # A red Vercel context on these repos is the author-seat refusal (gh drops its description from the rollup)
            known = [KNOWN_RED[0][2]] if any((n or "").startswith("Vercel") for n in red) else []
            real_red = [n for n in red if not (n or "").startswith("Vercel")]
            body = p.pop("body") or ""
            p["body_fail"] = None if p["isDraft"] else body_check(repo, p["number"], body)
            p.update(repo=repo, hours=round(hours_since(p["createdAt"]) or 0, 1), red=real_red, known_red=sorted(set(known)),
                     pending=len(pending), promote=p["baseRefName"] in ("main", "production") and
                     p["headRefName"].startswith(("chore/promote", "beta")))
            res.append(p)
    return res


def body_check(repo, n, body):
    """None when the guard's --check-body passes (or no guard is installed), else its refusal text."""
    if not os.path.exists(GUARD):
        return None
    try:
        r = subprocess.run(["python3", GUARD, "--check-body", repo, str(n)], input=body, capture_output=True, text=True, timeout=30)
    except Exception as e:
        return f"body check did not run: {e}"
    return None if r.returncode == 0 else ((r.stderr or r.stdout).strip().splitlines() or ["body check failed"])[-1][:120]


def blocked_reason(p):
    """Why a non-draft PR with no red check still cannot merge; None when it is truly ready."""
    if p.get("pending"):
        return "checks running"
    if p.get("body_fail"):
        return "PR body fails the merge check"
    if p.get("mergeStateStatus") in ("BLOCKED", "DIRTY", "BEHIND", "UNSTABLE"):
        return f"GitHub says {p['mergeStateStatus'].lower()} (a required check or review is missing)"
    return None


def idle_projects(ps, accounts):
    """Projects whose `tracker next` is NEW/LEFTOVER while their routine has no live run (T-100 c, d)."""
    out = []
    for p in ps:
        name, conf = p["project"], os.path.join(CONF, p["project"] + ".conf")
        if p["paused"] or not os.path.exists(conf):
            continue
        txt = open(conf).read()
        if re.search(r"^PAUSED=1", txt, re.M):
            continue
        rc, js = sh("tracker", "next", "--project", name, "--json")
        try:
            nx = json.loads(js)["next"] if rc == 0 else {}
        except (ValueError, KeyError):
            continue
        if nx.get("kind") not in ("NEW", "LEFTOVER"):
            continue
        live = unit_show(f"claude-routine@{name}.service", "ActiveState").get("ActiveState") in ("active", "activating")
        m = re.search(r"^PROFILE=(\S+)", txt, re.M)
        row = next((r for r in json.loads(js).get("leftover", []) if r["task"] == nx.get("task")), {})
        step = row.get("next_step", "")
        out.append({"project": name, "kind": nx["kind"], "task": nx.get("task"), "next_step": step, "pr": row.get("pr", ""),
                    "waits": nx["kind"] == "LEFTOVER" and waits_outside(step),
                    "kick": not live and usage_left((m.group(1) if m else "").split(","), accounts)})
    return out


def collect():
    ps = projects()
    jr = journal()
    return {"at": NOW.strftime("%Y-%m-%dT%H:%MZ"), "routines": routines(), "helpers": helpers(), "journal": jr,
            "projects": ps, "stale_claims": stale_claims(ps), "prs": prs(ps), "idle": idle_projects(ps, jr["accounts"])}


FOUNDER = ("decide", "broken")   # the only sections the message shows; review/builder/kick/park/evidence are handled silently
MARK_DIR = os.path.expanduser(os.environ.get("SUPERVISOR_MARK_DIR", "~/.cache/claude-routine"))
OUTSIDE = re.compile(r"\b(needs|waits? (on|for)|blocked (on|by))\b[^.]*\bT-\d+|\b(until|after|from) 20\d\d-\d\d-\d\d")
EVIDENCE_CARDS = (("skipped", "T-90"), ("billing", "T-98"), ("auth", "T-92"))   # skip / billing / auth counts, once a day


def marked(kind, name, today):
    return os.path.exists(os.path.join(MARK_DIR, f"supervisor.{kind}-{name}-{today}"))


def waits_outside(step):
    """A leftover whose Next step waits on another card or a calendar date: a builder cannot move it (T-100 d)."""
    return bool(OUTSIDE.search(step or ""))


def usage_left(profiles, accounts):
    """Some profile of the routine has not been skipped for usage, expired login or billing in the journal window."""
    def dead(a):
        w = accounts.get(a, {})
        return w.get("out of usage", 0) >= 3 or w.get("login expired") or w.get("subscription unusable")
    return any(not dead(a) for a in profiles)


def handoffs(f, its):
    """Silent work the session starts itself: reviewer for ready PRs, re-kick of idle queues, parking, daily evidence."""
    out, today = [], f["at"][:10]
    if any(i[0] == "review" for i in its) and not marked("kick", "pr-review", today):
        out.append(("kick", "kick:pr-review", "ready PRs go to the pr-review run", "claude-routine pr-review"))
    for p in f.get("idle", []):
        if p.get("waits") and p.get("task"):
            note = clean(f"waits on an outside fact, parked until it is met: {p['next_step']}")[:200]
            park = f"tracker park {p['task']} --project {p['project']} --note {json.dumps(note)}"
            pr = (p.get("pr") or "").lstrip("#")
            if pr.isdigit():  # T-89: a merged row waits on a prod check, owned by the daily verify-after-deploy run; park refuses it
                check = " ".join(p["next_step"].split())[:200]  # not clean(): it redacts the dates the check needs
                day = max([today] + re.findall(r"\b\d{4}-\d\d-\d\d\b", check))
                wait = f"tracker wait {p['task']} --project {p['project']} --pr {pr} --check {shlex.quote(check)} --from {day}"
                out.append(("park", f"park:{p['project']}:{p['task']}", f"{p['project']} {p['task']} waits on a prod check ({check})",
                            f"{wait} || {park}"))
            else:
                out.append(("park", f"park:{p['project']}:{p['task']}", f"{p['project']} {p['task']} parked ({note})", park))
        elif p["kick"] and not marked("kick", p["project"], today):
            out.append(("kick", f"kick:{p['project']}", f"{p['project']} has {p['kind']} work and nothing running, re-kicking once",
                        f"claude-routine {p['project']}"))
    acc, c = f["journal"]["accounts"], {"skipped": {}, "billing": {}, "auth": {}}
    for a, w in acc.items():
        for k, why in (("skipped", "out of usage"), ("billing", "subscription unusable"), ("auth", "login expired")):
            if w.get(why):
                c[k][a] = w[why]
    for k, card in EVIDENCE_CARDS:
        if c[k] and not marked("evidence", card, today):
            txt = f"{today} supervisor: {k} per account in 24h: " + ", ".join(f"{a} {n}" for a, n in sorted(c[k].items()))
            out.append(("evidence", f"evidence:{card}", f"evidence for {card}: {txt}",
                        f"tracker note {card} {json.dumps(txt)} --project agent-setup --label Evidence"))
    return out


def short(repo):
    return repo.split("/")[-1]


def age(h):
    return f"{h/24:.0f}d" if h >= 48 else f"{h:.0f}h"


def items(f):
    """(section, key, text, action) for every finding. section: ready | decide | broken. action: a reversible fix
    command the skill may run once, or None. Keys are stable across runs so unchanged items can be folded."""
    out = []
    for p in f["prs"]:
        if "error" in p:
            out.append(("broken", f"gh:{p['repo']}", f"{short(p['repo'])}: gh pr list failed, check gh auth on the VPS", None))
            continue
        tag, key, link = f"{short(p['repo'])}#{p['number']}", f"pr:{p['repo']}#{p['number']}", p["url"]
        why = blocked_reason(p)
        if p["red"]:
            act = f"gh run rerun --failed --repo {p['repo']} <run id of {p['red'][0]}>" if p["promote"] else None
            out.append(("broken", key + ":red", f"{tag} fix CI ({', '.join(p['red'][:2])}), {age(p['hours'])} old {link}", act))
        elif p["isDraft"] and p["promote"]:
            out.append(("broken", key + ":draft", f"{tag} promotion is a draft, finish it (checks green, then mark ready) {link}", None))
        elif p["isDraft"] and p["hours"] > PR_AGE_H:
            out.append(("builder", key + ":draft", f"{tag} finish or close draft, {age(p['hours'])} old {link}", None))
        elif p["isDraft"]:
            continue
        elif why == "checks running":
            continue
        elif p.get("mergeStateStatus") == "BEHIND":
            out.append(("broken", key + ":behind", f"{tag} update branch (behind base) {link}", f"gh pr update-branch {p['number']} --repo {p['repo']}"))
        elif why:
            out.append(("broken", key + ":blocked", f"{tag} fix: {why} {link}", None))
        elif not p["promote"] and (p.get("additions", 0) + p.get("deletions", 0)) > DIFF_MAX:
            out.append(("review", key + ":drift", f"{tag} drift: {p['additions'] + p['deletions']} lines changed (> {DIFF_MAX}), check it matches its card {link}", None))
        elif p["promote"]:
            out.append(("review", key, f"{tag} release {p['headRefName']}→{p['baseRefName']} {link}", None))
        elif p["hours"] > PR_AGE_H:
            out.append(("review", key, f"{tag} merge (green {age(p['hours'])}) {link}", None))
    known = {}
    for p in f["prs"]:
        for k in p.get("known_red") or []:
            known.setdefault((p["repo"], k), []).append(p["number"])
    for (repo, why), ns in sorted(known.items()):
        out.append(("broken", f"known:{repo}:{why}", f"{short(repo)} {why} on {len(ns)} PR(s), can't fix: needs a Vercel seat", None))
    for r in f["routines"]:
        if r["timer"] != "active":
            out.append(("broken", f"timer:{r['name']}", f"routine {r['name']} timer {r['timer']}, I'm fixing", None))
        elif r["result"] not in ("success", ""):
            out.append(("broken", f"run:{r['name']}", f"routine {r['name']} last run {r['result']}, re-kicking once", f"claude-routine {r['name']}"))
    for n in f["journal"]["not_started"]:
        out.append(("broken", f"run:{n}", f"routine {n} did not start in 24h, re-kicking once", f"claude-routine {n}"))
    for h in f["helpers"]:
        out.append(("broken", f"helper:{h['name']}", f"{h['name']} {h['timer']}/{h['result']}, I'm fixing", None))
    for a, why in sorted(f["journal"]["accounts"].items()):
        if "subscription unusable" in why:
            out.append(("decide", f"acct:{a}:billing", f"account {a}: pay the subscription (skipped {why['subscription unusable']}x, payment past due)", None))
        if "login expired" in why:
            out.append(("decide", f"acct:{a}:auth", f"account {a}: login expired ({why['login expired']}x), sign in again (access)", None))
        if why.get("out of usage", 0) >= 3:
            out.append(("broken", f"acct:{a}:usage", f"account {a} out of usage {why['out of usage']}x in 24h, can't fix: runs move to the next account", None))
    for s in f["stale_claims"]:
        if "error" in s:
            out.append(("broken", f"tracker:{s['project']}", f"{s['project']}: tracker list failed", None))
        elif s.get("blocked"):
            out.append(("decide", f"blocked:{s['project']}:{s['task']}", f"{s['project']} {s['task']} blocked {age(s['hours'])}: {s['blocker']}", None))
        else:
            out.append(("broken", f"claim:{s['project']}:{s['task']}", f"{s['project']} {s['task']} claim idle {age(s['hours'])}, no PR: releasing",
                        f"tracker release {s['task']} --project {s['project']}"))
    out += handoffs(f, out)
    return out


REDACT = [re.compile(r) for r in (r"[\w.+-]+@[\w-]+\.[\w.]+", r"\+?\d[\d -]{8,}\d", r"\b[\w.-]+@[a-z]{3,}\b",
                                   r"(gh[pousr]_|sk-|xox[bp]-|AKIA)[A-Za-z0-9_-]{8,}", r"\b[A-Za-z0-9_-]{32,}\b")]


def clean(text):
    """No email, phone, UPI id or token-shaped string leaves the scan (PR titles and guard text are untrusted)."""
    for r in REDACT:
        text = r.sub("[redacted]", text)
    return text


SEEN = os.path.expanduser(os.environ.get("SUPERVISOR_SEEN", "~/.cache/claude-routine/supervisor-seen.json"))


def dedupe(its, seen, today):
    """Split into (show, folded). An item already sent today is folded (counted, not repeated). first-seen dates
    are kept so a folded or repeated item shows its age."""
    show, folded = [], []
    for it in its:
        rec = seen.get(it[1], {})
        (folded if rec.get("sent") == today else show).append(it)
    return show, folded


def message(f, seen=None, today=None):
    seen = {} if seen is None else seen
    today = today or f["at"][:10]
    its = [i for i in items(f) if i[0] in FOUNDER]   # T-100: only the 5 ask classes and breakage reach him
    show, folded = dedupe(its, seen, today)
    if not its:
        return f"✅ Supervisor {f['at'][11:16]} UTC: all {len(f['routines'])} routines ran, nothing waits on you, CI green."
    n = {k: sum(1 for i in its if i[0] == k) for k in FOUNDER}
    mark = "❌" if n["broken"] and not n["decide"] else "⚠️"
    lines = [f"{mark} Supervisor {f['at'][11:16]} UTC: {n['decide']} for you, {n['broken']} broken"]
    budget = 13 if folded else 14
    for sec, title in (("decide", "Needs you (money, send, irreversible, access, personal)"),
                       ("broken", "Broken (I'm fixing / can't fix)")):
        sec_items = [i for i in show if i[0] == sec]
        if not sec_items or budget < 2:
            continue
        lines.append(title)
        budget -= 1
        take = sec_items if len(sec_items) <= budget else sec_items[:budget - 1]
        lines += [clean(f"• {i[2]}") for i in take]
        budget -= len(take)
        if len(take) < len(sec_items):
            lines.append(f"• +{len(sec_items) - len(take)} more (scan.py)")
            budget -= 1
    if folded:
        lines.append(f"Unchanged since this morning: {len(folded)} item(s) ({', '.join(i[1].split(':', 1)[1] for i in folded[:3])}{'…' if len(folded) > 3 else ''})")
    return "\n".join(lines[:15])


def mark_sent(f, seen, today):
    for it in (i for i in items(f) if i[0] in FOUNDER):
        rec = seen.setdefault(it[1], {"first": f["at"]})
        rec["sent"] = today
    for k in [k for k, v in seen.items() if v.get("sent", "") < today and k not in {i[1] for i in items(f) if i[0] in FOUNDER}]:
        del seen[k]   # gone from the scan: forget it
    return seen


def load_seen():
    try:
        return json.load(open(SEEN))
    except (OSError, ValueError):
        return {}


if __name__ == "__main__":
    facts = collect()
    if "--message" in sys.argv or "--sent" in sys.argv:
        seen, today = load_seen(), facts["at"][:10]
        print(message(facts, seen, today))
        if "--sent" in sys.argv:   # the skill calls this only after claude-notify succeeded
            os.makedirs(os.path.dirname(SEEN), exist_ok=True)
            json.dump(mark_sent(facts, seen, today), open(SEEN, "w"))
    elif "--full" in sys.argv:   # debugging only: every raw fact
        print(json.dumps(facts, indent=1))
    else:   # what the model reads: the findings only, capped (~4k tokens)
        its = [dict(section=i[0], key=i[1], text=clean(i[2]), action=i[3]) for i in items(facts)]
        out = json.dumps({"at": facts["at"], "routines": len(facts["routines"]), "items": its[:40],
                          "more": max(0, len(its) - 40)}, separators=(",", ":"))
        print(out[:16000])
