"""A routine session never waits in its own turn (T-249): a `sleep` above 60 s, `gh run watch` and `gh pr checks --watch`
hold the session and its tokens while CI runs. The wait belongs to `pr-watch add <n> -R <repo> --then merge|promote`,
whose timer merges or promotes on green. Routine sessions only (cwd under the routine root, as check_routine_merge reads
it); an interactive or laptop session is not touched. The command is split into shell words, so text that names a wait
(a commit message, a grep, an echo) is not a wait. A duration the hook cannot read (`sleep $N`) is allowed: this rule
saves tokens, it guards nothing."""
import os, re

from .common import deny
from .merge import ROUTINE_ROOT, RUNS_TEXT, command_words

WRAP = {"do", "then", "else", "elif", "while", "until", "if", "!", "{", "}", "time", "sudo", "-n", "env", "nohup",
        "command", "exec", "nice", "timeout"}
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
LIMIT = 60
HELP = ("a routine session does not wait in its own turn. Hand the wait to the timer with `pr-watch add <n> -R <repo> "
        "--then merge|promote`, end the turn, and let it merge or promote on green.")


def seconds(arg):
    """sleep's argument in seconds; None when it is not a plain number (a variable, an expression)."""
    if arg == "infinity" or arg == "inf":
        return float("inf")
    m = re.fullmatch(r"(\d+(?:\.\d+)?|\.\d+)([smhd]?)", arg)
    return float(m.group(1)) * UNITS[m.group(2) or "s"] if m else None


def is_sleep_over_limit(w):
    for i, x in enumerate(w):
        if os.path.basename(x) != "sleep":
            continue
        if not all(p in WRAP or re.fullmatch(r"-\S*|\d+[smhd]?", p) for p in w[:i]):
            continue
        vals = [seconds(a) for a in w[i + 1:]]
        if vals and None not in vals and sum(vals) > LIMIT:
            return True
    return False


def is_watch(w):
    for i in range(len(w)):
        if w[i:i + 3] == ["gh", "run", "watch"]:
            return True
        if w[i:i + 3] == ["gh", "pr", "checks"] and "--watch" in w[i + 3:]:
            return True
    return False


def waits(cmd, depth=0):
    words = command_words(cmd)
    if words is None:
        return False  # allow-failopen: an unparsable command is left to the other rules
    for w in words:
        if is_sleep_over_limit(w) or is_watch(w):
            return True
        if depth < 3 and os.path.basename(w[0]) in RUNS_TEXT:
            if any(re.search(r"\s", x) and waits(x, depth + 1) for x in w[1:]):
                return True  # bash -c '...', ssh host '...': the text runs as a command
    return False


def check_routine_wait(cmd, cwd):
    if not (cwd.rstrip("/") + "/").startswith(ROUTINE_ROOT.rstrip("/") + "/"):
        return
    if waits(cmd):
        deny(HELP)
