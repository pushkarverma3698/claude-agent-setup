"""Saved founder credentials (T-154). Founder order 2026-12-14: a key he gave once is never asked for again.
Convention: ~/.config/<project>/*.env on founderos-vps, mode 600 (BachelorHouse Razorpay test keys live in
~/.config/bachelorhouse/razorpay-test.env). A blocker that asks him for a key is refused while a matching file exists,
unless the line cites the `.config/<project>` path it checked (then the agent looked and the file lacks what it needs).

Read by verdict-stop.py (the closing `access:` / `needs founder` / `Verdict: NO:` line) and token-guard.py
(`tracker block ... --needs founder`). Self-contained: no policy file, no network. CRED_ROOT overrides ~/.config (tests).
"""
import glob, os, re

# A line that hands a blocker to the founder: an ask label, a `needs founder` note, a NO verdict, a tracker block.
BLOCKER = re.compile(r"^[\s*_>`#-]*(?:\d+[.)]\s*)?[*_]*(?:(?:needs\s+)?access[*_]*\s*:|.*\bneeds?\s+(?:the\s+)?founder\b"
                     r"|verdict:\s*no\s*:|.*\btracker\s+block\b)", re.I)
KEY = re.compile(r"\b(?:api[\s_-]?keys?|keys?|key[\s_-]?id|credentials?|creds|tokens?|secrets?|passwords?|\.env)\b"
                 r"|--why[=\s]+(?:secret|access)\b", re.I)
CITED = re.compile(r"\.config/[\w.-]+")
# env-file stem words too generic to name a service
STOP = {"test", "live", "prod", "keys", "local", "secret", "secrets", "token", "tokens", "config", "staging", "creds"}
# a project dir and the names its repos, trackers and routines go by
ALIASES = {"bachelorhouse": ("bachelorhouse", "bhmorning", "bhclient", "bhtask"),
           "oplify": ("oplify",), "founderos": ("founderos",)}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def saved():
    """{project dir name: [its *.env paths]} under the credentials root."""
    root = os.environ.get("CRED_ROOT") or os.path.expanduser("~/.config")
    out = {}
    for f in sorted(glob.glob(os.path.join(root, "*", "*.env"))):
        out.setdefault(os.path.basename(os.path.dirname(f)), []).append(f)
    return out


def _words(project, files):
    """Normalised names that point at this project's saved keys: the dir, its aliases, service words of the stems."""
    words = {norm(project), *ALIASES.get(norm(project), ())}
    for f in files:
        words |= {w for w in re.split(r"[^a-z0-9]+", os.path.basename(f)[:-4].lower()) if len(w) >= 4 and w not in STOP}
    return {w for w in words if w}


def unchecked(line, context=""):
    """The saved env files a blocker line should have been answered from, or [] when it is not such a line."""
    if not KEY.search(line) or CITED.search(line):
        return []
    text, ctx = norm(line), norm(context)
    hits = []
    for project, files in saved().items():
        words = _words(project, files)
        if any(w in text for w in words) or any(w in ctx for w in ALIASES.get(norm(project), (norm(project),))):
            hits += files
    return hits


def message(line, files):
    shown = ", ".join(files)
    return (f"Saved founder credentials exist ({shown}) for this blocker: `{line.strip()[:160]}`. Read the file "
            "(`set -a; . <file>; set +a`) and carry on. A key he gave once is never asked for again (founder order "
            "2026-12-14). Only if the file truly lacks what you need, say which variable is missing and cite the "
            "`.config/<project>` path you checked on that line.")


def blocker_problems(text, context=""):
    """One reason per blocker line in text that asks for a key a saved env file covers."""
    out = []
    for line in text.splitlines():
        if BLOCKER.match(line):
            files = unchecked(line, context)
            if files:
                out.append(message(line, files))
    return out


TRACKER_BLOCK = re.compile(r"\btracker\s+(?:--project[=\s]+\S+\s+)?block\b")
NEEDS_FOUNDER = re.compile(r"--needs[=\s]+founder\b")


def check_tracker_block(cmd, cwd):
    """token-guard (VPS Bash): `tracker block ... --needs founder` asking for a key that is saved is refused."""
    if not TRACKER_BLOCK.search(cmd) or not NEEDS_FOUNDER.search(cmd):
        return
    files = unchecked(" ".join(cmd.split()), cwd or "")
    if files:
        from token_guard.common import deny
        deny(message("tracker block " + cmd.split("block", 1)[1].strip(), files))
