"""The `routine/review` commit status is posted only by `review-pr ... --post` (T-259). A lead session posted it by hand
with `gh api .../statuses/<sha> -f context=routine/review` and pr-automerge and pr-intake took that as an independent
review. Any other way of writing that status is refused, success or failure: gh api with -f/-F/--field/--raw-field,
--input (a file naming the context, a file that cannot be read, stdin), and curl to the same endpoint. A read of the
status (explicit GET, or no body flags) stays allowed, and so does `review-pr` itself, which posts from its own script."""
import os, re

from .common import deny

CONTEXT = re.compile(r"routine(?:/|%2f)review", re.I)
HELP = ("only `review-pr --pr <n> --repo <owner/repo> --task T-NNN --project <p> --post` posts it: it picks the reviewer "
        "(never the builder's model family), reviews the PR's head and posts the status and the comment together.")


def segments(cmd):
    """cmd cut at ; & | and line breaks that are outside quotes (a `;` inside a description stays in its segment)."""
    out, cur, q, esc = [], [], None, False
    for ch in cmd:
        if esc:
            cur.append(ch); esc = False
        elif ch == "\\" and q != "'":
            cur.append(ch); esc = True
        elif q:
            cur.append(ch); q = None if ch == q else q
        elif ch in "'\"":
            cur.append(ch); q = ch
        elif ch in ";&|\n":
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [s for s in out if s.strip()]


def input_harmless(seg, cmd, cwd):
    """Whether the --input body of seg can be read, and does not name the context. `-` (stdin) is readable only as a
    heredoc in cmd itself."""
    m = re.search(r"--input[ =]+(['\"]?)([^\s'\"]+)\1", seg)
    if not m:
        return True
    target = m.group(2)
    if target == "-":
        return "<<" in cmd and not CONTEXT.search(cmd)
    try:
        with open(os.path.join(cwd, os.path.expanduser(target)), encoding="utf-8", errors="replace") as fh:
            return not CONTEXT.search(fh.read(1_000_000))
    except OSError:
        return False  # a body that cannot be read cannot be shown harmless (fail closed)


def check_review_status_post(cmd, cwd):
    for seg in segments(cmd):
        if not re.search(r"statuses/", seg):
            continue
        if re.search(r"\bgh\s+api\b", seg):
            m = re.search(r"(?<![\w-])(?:-X|--method)(?:\s+|=|(?=[A-Za-z]))['\"]?([A-Za-z]+)", seg)
            method = m.group(1).upper() if m else None
            fields = re.search(r"(?:^|\s)(?:-f|-F|--field|--raw-field)(?:[ =]|(?=\w))", seg)
            body = fields or re.search(r"--input\b", seg)
            write = method in ("POST", "PUT", "PATCH") or (method is None and body)
        elif re.search(r"\bcurl\b", seg):
            m = re.search(r"(?:-X|--request)[ =]*['\"]?([A-Za-z]+)", seg)
            method = m.group(1).upper() if m else None
            write = method in ("POST", "PUT", "PATCH") or (method is None and re.search(
                r"(?:^|\s)(?:-d|--data(?:-raw|-binary|-urlencode|-ascii)?|--json|-F|--form|-T|--upload-file)\b", seg))
        else:
            continue
        if not write:
            continue
        unknown = re.search(r"(?:^|[\s'\"])context(?:=|\":\s*\")[\"']?[^\s'\"]*[$`]", seg)  # a context built by the shell
        if CONTEXT.search(seg) or unknown or not input_harmless(seg, cmd, cwd):
            deny("the `routine/review` status is not posted by hand: " + HELP)
