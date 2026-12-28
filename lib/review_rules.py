"""Rules review-pr applies in code, never the model (T-337): the verdict, the wait for running CI, and the checks that move to after deploy."""
import json
import re
import subprocess
import sys
from pathlib import Path

MAX_CI_WAITS = 2  # build-dispatch resumes a build that got no verdict twice; the review after that must give one
WAITS_RE = re.compile(r"\b(pending|in[_ ]progress|queued|still running)\b", re.I)
RUNNING_RE = re.compile(r"(?m)^- .*: (?:queued|in_progress|waiting|requested|pending)$")


def decide_verdict(parsed: dict, criteria: list[tuple[str, str]], risky: bool = False) -> tuple[str, list[str]]:
    """(pass|fail, the checks left for after deploy)."""
    crit_map, live_checks, unproven, all_ok = dict(criteria), [], [], True
    for ln in parsed["lines"]:
        cid, st = ln["id"], ln["status"]
        text = crit_map[cid]
        if st == "met":
            continue
        if st == "live" and cid.startswith("D"):  # code proven, the rest needs days or production data: a check after deploy
            live_checks.append(text)
        elif st == "not_proven" and cid.startswith("D") and text.strip().lower().startswith("real path:"):
            live_checks.append(text)
        elif st == "not_proven" and cid.startswith("D"):
            unproven.append(text)
        else:
            all_ok = False
    if any(f["severity"] == "blocker" for f in parsed["findings"]):
        all_ok = False
    if unproven:  # normal work: "cannot tell" alone is checked after deploy. Not when nothing at all was shown to work
        shown = any(ln["status"] != "not_proven" for ln in parsed["lines"] if ln["id"].startswith("D"))
        if risky or not shown:
            all_ok = False
        live_checks += unproven
    return ("pass" if all_ok else "fail"), live_checks


def ci_wait(parsed: dict, ci_text: str, counter: Path, sha: str) -> str | None:
    """Why there is no verdict yet: every unproven line waits on a check still running on this commit. None: judge it now.
    The waits of one commit are counted in `counter`; one that cannot be written means no wait, so nothing loops."""
    running = len(RUNNING_RE.findall(ci_text))
    unproven = [ln for ln in parsed["lines"] if ln["status"] == "not_proven"]
    if not running or not unproven or not all(WAITS_RE.search(ln["evidence"]) for ln in unproven):
        return None
    if any(ln["status"] == "not_met" for ln in parsed["lines"]) or any(f["severity"] == "blocker" for f in parsed["findings"]):
        return None
    try:
        waited = int(counter.read_text(encoding="utf-8")) if counter.is_file() else 0
        if waited >= MAX_CI_WAITS:
            return None
        counter.parent.mkdir(parents=True, exist_ok=True)
        counter.write_text(str(waited + 1), encoding="utf-8")
    except (OSError, ValueError):
        return None
    return f"no verdict yet: {running} check(s) still running on {sha[:12]} and the only unproven lines wait on them (wait {waited + 1} of {MAX_CI_WAITS})"


def with_live_checks(body: str, checks: list[str]) -> str | None:
    """The PR body with every check on its `Verify after deploy:` line, where tracker reads it; None when they are there already."""
    rx = re.compile(r"(?im)^([ \t>*_-]*Verify after deploy[ \t*_]*:[ \t*_]*)(.*)$")
    found = list(rx.finditer(body))
    missing = [c for c in checks if not any(c in m.group(2) for m in found)]
    if not missing:
        return None
    add = "; ".join(missing)
    if not found:  # as a list item: pr-automerge's risky-path gate wants the line unindented, and a reviewer's check must not satisfy it
        return f"{body.rstrip()}\n\n- Verify after deploy: {add}\n"
    m = found[0]
    was = m.group(2).strip()
    now = add if not was or re.match(r"(none|n/?a)\b", was, re.I) else f"{was}; {add}"
    return body[:m.start()] + m.group(1) + now + body[m.end():]


def fit_diff(diff: str, room: int, rng: str) -> tuple[str, str]:
    """(the file diffs that fit in room bytes, code before docs before tests before test data; a note naming the rest)."""
    if len(diff.encode("utf-8")) <= room:
        return diff, ""
    parts = [p for p in re.split(r"(?m)^(?=diff --git )", diff) if p.strip()]
    name = lambda p: p.split("\n", 1)[0].rsplit(" b/", 1)[-1]
    def rank(p):
        n = name(p).lower()
        return 3 if re.search(r"testdata/|fixtures?/|\.golden|\.snap$|lock\.(json|yaml)$|\.lock$", n) else 2 if re.search(r"(^|[/_.-])tests?([/_.-]|$)|\.spec\.", n) else 1 if n.endswith(".md") else 0
    shown, left = [], []
    for p in sorted(parts, key=rank):
        size = len(p.encode("utf-8"))
        if size <= room:
            shown.append(p); room -= size
        else:
            left.append(name(p))
    note = ("\n\nThe diff is larger than this brief. These changed files are NOT shown above. Read each one before you answer, with "
            f"`git diff {rng} -- <file>` in your working directory:\n" + "\n".join(f"- {n}" for n in left)) if left else ""
    return "".join(shown), note


def gate_summary(text: str, keep: int = 15) -> str:
    """Each command line (`$ cmd`) and the last lines it printed: the reviewer needs the result, not the whole log."""
    out: list[str] = []
    for part in re.split(r"(?m)^(?=\$ )", text):
        ls = part.splitlines()
        head, rest = (ls[:1], ls[1:]) if part.startswith("$ ") else ([], ls)
        out += head + ([f"[{len(rest) - keep} lines left out]"] if len(rest) > keep else []) + rest[-keep:]
    return "\n".join(out)


def load_reuse(f: Path) -> dict | None:
    """A kept pass or fail with its lines, or None. Only judged answers are ever kept; anything unreadable is a new review."""
    try:
        out = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return out if isinstance(out, dict) and out.get("verdict") in ("pass", "fail") and isinstance(out.get("lines"), list) and isinstance(out.get("findings"), list) else None


def keep_verdict(f: Path, out: dict) -> None:
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print(f"review-pr: warn: the verdict was not kept for reuse: {e}", file=sys.stderr)


def pick_agy(users: list[str], model: str, routing: Path, quota_cmd: list[str]) -> str | None:
    """The first listed account with quota left in the model's group (agent-quota reports what remains, and caches it).
    One account, an unknown model, a failing agent-quota or none with quota: the first listed, as before."""
    if len(users) < 2:
        return users[0] if users else None
    try:
        specs = json.loads(routing.read_text(encoding="utf-8"))["models"].values()
        group = next(s["quota"] for s in specs if s.get("model") == model and s.get("quota"))
        for user in users:  # agent-quota exits 1 when the state is not ok, and still prints it
            q = json.loads(subprocess.run(quota_cmd + ["--user", user, "--json"], capture_output=True, text=True, timeout=90).stdout)
            left = (q.get("groups") or {"gemini": q}).get(group) or {}
            if q.get("state") == "ok" and (left.get("weekly") or 0) > 0 and (left.get("five_hour") or 0) > 0:
                return user
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, subprocess.TimeoutExpired) as e:
        print(f"review-pr: warn: agy quota not read, using {users[0]}: {e}", file=sys.stderr)
    return users[0]
