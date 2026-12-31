"""Shared helpers for coding-agent harness adapters (standard library only)."""
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

STATUSES = ("ok", "limit", "auth", "denied", "empty", "timeout", "error", "config")

SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "USER",
    "LOGNAME",
    "SHELL",
    "TZ",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_DATA_HOME",
)

HARNESS_ENV_KEYS = {
    "claude": ("CLAUDE_CONFIG_DIR",),
    # oai: the endpoint is set by the adapter; the one key is added by the adapter from the variable the routing entry names, never from here
    "oai": ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"),
    # GIT_CONFIG_*: sandbox-run's safe.directory; without it git refuses the builder's worktree ("dubious ownership")
    "agy": ("AGY_CONFIG_DIR", "ANTIGRAVITY_CONFIG_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"),
}

SECRET_KEY_RE = re.compile(
    r"(?:^GH_TOKEN$|^GITHUB_TOKEN$|_TOKEN$|_KEY$|_SECRET$|PASSWORD|PASSWD|CREDENTIAL|APIKEY)",
    re.IGNORECASE,
)

ISO_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2}))\b"
)

RESETS_IN_RE = re.compile(r"\bresets in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)

MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_MONTH_PAT = "|".join(sorted(MONTHS, key=len, reverse=True))
RESETS_AT_RE = re.compile(
    rf"\bresets(?:\s+at)?\s+"
    rf"(?:(?P<month>{_MONTH_PAT})\.?\s+(?P<day>\d{{1,2}})(?:,?\s+(?P<year>\d{{4}}))?(?:,|\s+at)?\s+)?"
    rf"(?P<hour>\d{{1,2}})(?::(?P<minute>\d{{2}}))?\s*(?P<ampm>[ap]m)\b"
    rf"(?:\s*\((?P<tz>[^)]+)\)|\s+(?P<tz2>UTC)\b)?",
    re.IGNORECASE,
)

LIMIT_RE = re.compile(
    r"quota|rate[\s_-]?limit|resource_exhausted|limit\s+reached|usage\s+limit|session\s+limit|too\s+many\s+requests|hit\s+your\b.{0,30}\blimit",
    re.IGNORECASE,
)

AUTH_RE = re.compile(
    # the last four are Claude's, as claude-routine's probe_verdict knows them: that account cannot run now
    r"not\s+signed\s+in|unauthenticated|\blogin\b|log\s+in|sign\s+in|invalid\s+api\s+key|oauth"
    r"|authenticat|past\s+due|organization\s+has\s+disabled|can't\s+use\s+your\s+claude\s+subscription",
    re.IGNORECASE,
)

DENIED_RE = re.compile(r"auto-denied|permission\s+denied", re.IGNORECASE)


def clean_env(harness: str, base_env=None) -> dict:
    """Return a minimal child environment without tokens, keys, or secrets."""
    src = os.environ if base_env is None else base_env
    allow = set(SAFE_ENV_KEYS) | set(HARNESS_ENV_KEYS.get(harness, ()))
    out = {}
    for k in allow:
        if k in src and not SECRET_KEY_RE.search(k):
            out[k] = src[k]
    return out


def resolve_binary(name: str, env=None):
    """Absolute path of a runner binary, or None. Order: $<NAME>_BIN (lane/account conf), PATH, then the usual
    install dirs, so an account whose login PATH lacks ~/.local/bin (agy-1, alt) still finds it (T-271)."""
    src = os.environ if env is None else env
    conf = src.get(f"{name.upper()}_BIN")
    if conf:
        return conf if os.path.isfile(conf) and os.access(conf, os.X_OK) else None
    found = shutil.which(name, path=src.get("PATH") or "")
    if found:
        return os.path.abspath(found)
    homes = [src.get("HOME") or "", os.environ.get("HOME") or "", "/home/claude-agent"]
    for d in [os.path.join(h, ".local", "bin") for h in homes if h] + ["/usr/local/bin", "/usr/bin"]:
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _utc_ref(now=None) -> datetime.datetime:
    if now is None:
        return datetime.datetime.now(datetime.timezone.utc)
    if isinstance(now, str):
        t = datetime.datetime.fromisoformat(now.replace("Z", "+00:00"))
        return t.astimezone(datetime.timezone.utc) if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)
    return now.astimezone(datetime.timezone.utc) if now.tzinfo else now.replace(tzinfo=datetime.timezone.utc)


def extract_reset_at(text: str, now=None):
    """Return the first valid ISO-8601 timestamp in text, else agy's "Resets in 3h35m49s", else Claude's
    "resets [Mon D,] H[:MM]am/pm [(UTC)]" relative to now (default UTC now), or None."""
    if not text:
        return None
    for m in ISO_RE.finditer(text):
        cand = m.group(1)
        try:
            datetime.datetime.fromisoformat(cand.replace("Z", "+00:00"))
        except ValueError:
            continue
        return cand
    ref = _utc_ref(now)
    m = RESETS_IN_RE.search(text)  # agy: "Resets in 3h35m49s."
    if m and any(m.groups()):
        h, mi, se = (int(x or 0) for x in m.groups())
        at = ref + datetime.timedelta(hours=h, minutes=mi, seconds=se)
        return at.strftime("%Y-%m-%dT%H:%M:%SZ")
    for m in RESETS_AT_RE.finditer(text):  # claude: "resets 4pm (UTC)", "resets Dec 28, 6am (UTC)"
        tz = (m.group("tz") or m.group("tz2") or "").strip()
        if tz and tz.upper() != "UTC":
            continue
        hour = int(m.group("hour"))
        minute = int(m.group("minute") or 0)
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            continue
        hour24 = (hour % 12) + (12 if m.group("ampm").lower() == "pm" else 0)
        month_s = m.group("month")
        if month_s:
            month = MONTHS[month_s.lower()]
            day = int(m.group("day"))
            year_s = m.group("year")
            year = int(year_s) if year_s else ref.year
            try:
                at = datetime.datetime(year, month, day, hour24, minute, 0, tzinfo=datetime.timezone.utc)
            except ValueError:
                continue
            if not year_s and at < ref - datetime.timedelta(days=180):
                try:
                    at = datetime.datetime(year + 1, month, day, hour24, minute, 0, tzinfo=datetime.timezone.utc)
                except ValueError:
                    continue
        else:
            at = ref.replace(hour=hour24, minute=minute, second=0, microsecond=0)
            if at <= ref:
                at += datetime.timedelta(days=1)
        return at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def is_denied_text(text: str) -> bool:
    return bool(text and DENIED_RE.search(text))


def classify_error(text: str):
    """Classify an error text as limit, auth, denied, or None."""
    if not text:
        return None
    if LIMIT_RE.search(text):
        return "limit"
    if AUTH_RE.search(text):
        return "auth"
    if DENIED_RE.search(text):
        return "denied"
    return None


def pgrp_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def kill_pgrp(pgid: int, grace: float = 0.4) -> None:
    """Terminate an entire process group: SIGTERM, brief grace, then SIGKILL."""
    if not pgrp_alive(pgid):
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not pgrp_alive(pgid):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError:
        return
    kill_deadline = time.monotonic() + 1.0
    while time.monotonic() < kill_deadline:
        if not pgrp_alive(pgid):
            return
        time.sleep(0.02)


def run_in_pgrp(cmd, cwd, env, timeout=None, stdin_text=None, on_pgid=None):
    """Run cmd in its own process group and kill the whole group on timeout, error, or exit."""
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError:
        return None, "", f"{cmd[0]} not found on PATH", False, round(time.monotonic() - t0, 3)

    pgid = proc.pid
    if on_pgid is not None:
        on_pgid(pgid)

    timed_out = False
    stdout = ""
    stderr = ""
    try:
        try:
            stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_pgrp(pgid)
            try:
                stdout, stderr = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    finally:
        kill_pgrp(pgid)
        if proc.poll() is None:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    elapsed = round(time.monotonic() - t0, 3)
    return proc.returncode, stdout or "", stderr or "", timed_out, elapsed


def parse_json_output(stdout: str):
    """Parse a JSON object from stdout (whole output or last JSON-object line)."""
    s = (stdout or "").strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    for line in reversed(s.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None


def make_result(
    status: str,
    *,
    session_id=None,
    model: str = "",
    tokens=None,
    seconds: float = 0.0,
    text: str = "",
    reset_at=None,
    error=None,
) -> dict:
    tok = tokens or {}
    return {
        "status": status,
        "session_id": session_id,
        "model": model,
        "tokens": {
            "in": int(tok.get("in") or 0),
            "out": int(tok.get("out") or 0),
            "cached": int(tok.get("cached") or 0),
            **{k: int(tok[k]) for k in ("cache_write", "cache_write_5m") if tok.get(k)},
        },
        "seconds": round(float(seconds), 3),
        "text": str(text or ""),
        "reset_at": reset_at,
        "error": error,
    }
