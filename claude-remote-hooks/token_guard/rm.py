"""Recursive force delete on the VPS: allowed on scratch only (T-14).

The settings deny `Bash(rm -rf *)` refused every cleanup, scratch included (34 refusals 11-23..30, all on /tmp/x-*,
worktree node_modules/.next or ~/.npm), and an allow cannot carve an exception out of a deny. This rule replaces that
deny: it reads each path and allows only /tmp/<name>, /var/tmp/<name> and node_modules, .next or dist inside a
.claude/worktrees/<name> worktree. It is stricter than the deny it replaces, which `rm -r -f ~` never matched.
"""
import glob, os, re, shlex

from .common import deny

SCRATCH = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp")
RESERVED = re.compile(r"^(claude|tmux|systemd|cc-daemon|snap|\.)")  # tmp roots other programs own
BUILD = re.compile(r"/\.claude/worktrees/[^/]+/(?:[^/]+/)*(?:node_modules|\.next|dist)(?:/.*)?$")
WRAPPERS = {"command", "builtin", "exec", "nohup", "time", "nice", "ionice", "env", "sudo", "doas", "timeout"}
SHELLS = {"bash", "sh", "zsh", "dash"}
SEP = set("();<>|&\n")
HELP = ("rm -rf is allowed only on scratch: /tmp/<name> or /var/tmp/<name> (e.g. /tmp/x-$$), and node_modules, .next "
        "or dist inside a .claude/worktrees/<name> worktree, as literal paths (no variables but $$, no `..`, no "
        "xargs or find -exec). Anything else: delete the exact files without -rf, `npm cache clean --force` for "
        "~/.npm, or report it to the founder.")


def tokens(cmd):
    lex = shlex.shlex(cmd.replace("$$", "1"), posix=True, punctuation_chars="();<>|&")
    lex.whitespace_split, lex.whitespace, lex.commenters = True, " \t\r", ""
    lex.wordchars += "\n"
    out = []
    try:
        for t in lex:
            out.extend(x for x in re.split(r"(\n)", t) if x)
    except ValueError:
        return None  # unbalanced quotes: bash would refuse it too
    return out


def segments(toks):
    """Commands split on separators; a redirect op swallows its target (and a fd number before it)."""
    seg, skip = [], False
    for t in toks:
        if set(t) <= SEP:
            if "<" in t or ">" in t:
                if seg and seg[-1].isdigit():
                    seg.pop()
                skip = True
                continue
            if seg:
                yield seg
            seg = []
            continue
        if skip:
            skip = False
            continue
        seg.append(t)
    if seg:
        yield seg


def rm_args(seg):
    """(args, how) for an rm in this segment: how is 'cmd', or 'unknown' when its paths come from xargs/-exec."""
    i = 0
    while i < len(seg) and re.match(r"^\w+=", seg[i]):
        i += 1
    while i < len(seg) and os.path.basename(seg[i]) in WRAPPERS:
        name = os.path.basename(seg[i]); i += 1
        while i < len(seg) and (seg[i].startswith("-") or re.match(r"^\w+=", seg[i])):
            i += 1
        if name == "timeout" and i < len(seg):
            i += 1
    if i < len(seg) and seg[i].lstrip("\\") in ("rm", "/bin/rm", "/usr/bin/rm"):
        return seg[i + 1:], "cmd"
    for j, t in enumerate(seg):
        if t in ("xargs", "-exec", "-execdir", "-ok") or os.path.basename(t) == "xargs":
            for k in range(j + 1, len(seg)):
                if seg[k].lstrip("\\") in ("rm", "/bin/rm", "/usr/bin/rm"):
                    return seg[k + 1:], "unknown"
    return None, None


def recursive_force(args):
    r = f = False
    for a in args:
        if a == "--":
            break
        if a in ("--recursive",):
            r = True
        elif a == "--force":
            f = True
        elif a == "--no-preserve-root":
            return True, True, True
        elif re.match(r"^-[A-Za-z]+$", a):
            r = r or "r" in a or "R" in a
            f = f or "f" in a
    return r, f, False


def allowed(path):
    """None if path is scratch, else why not."""
    if any(c in path for c in "$`"):
        return "a variable or command substitution (only $$ is allowed)"
    if ".." in path.split("/"):
        return "a `..` component"
    p = os.path.normpath(os.path.expanduser(path))
    if BUILD.search(p):
        if any(c in p for c in "*?["):
            return "a glob in a worktree path"
        hits = [p]
    else:
        hits = [p] + glob.glob(p)
    for h in hits:
        real = os.path.realpath(h)
        if BUILD.search(real) and not any(c in real for c in "*?["):
            continue
        root = next((s for s in SCRATCH if real.startswith(s + "/")), None)
        if not root:
            return "outside /tmp, /var/tmp and worktree build dirs"
        first = real[len(root) + 1:].split("/")
        if not re.match(r"^[\w-]+$|^[\w-]{2,}", first[0]):  # a name, or a glob with a 2+ char literal prefix
            return "the scratch root itself or a bare glob in it"
        if RESERVED.match(first[0]) and len(first) < 3:
            return f"{first[0]} at the top of the tmp dir belongs to another program"
    return None


def check_rm(cmd, cwd, depth=0):
    if "rm" not in cmd:
        return
    toks = tokens(cmd)
    if toks is None:
        return
    here = cwd
    for seg in segments(toks):
        base = os.path.basename(seg[0])
        if base == "cd":
            d = seg[1] if len(seg) > 1 else "~"
            here = None if ("$" in d or d == "-" or here is None and not d.startswith(("/", "~"))) else \
                os.path.join(here or "/", os.path.expanduser(d))
            continue
        if base in SHELLS and "-c" in seg and depth < 3:
            k = seg.index("-c")
            if k + 1 < len(seg):
                check_rm(seg[k + 1], here or cwd, depth + 1)
            continue
        args, how = rm_args(seg)
        if args is None:
            continue
        r, f, nopreserve = recursive_force(args)
        if not (r and f):
            continue
        if nopreserve:
            deny("rm --no-preserve-root is never allowed. " + HELP)
        if how == "unknown":
            deny("rm -rf on paths from xargs or find -exec cannot be checked. " + HELP)
        seen_dd = False
        for a in args:
            if a == "--" and not seen_dd:
                seen_dd = True
                continue
            if a.startswith("-") and not seen_dd:
                continue
            if not os.path.isabs(os.path.expanduser(a)) and here is None:
                deny(f"rm -rf {a}: relative to a directory this guard cannot work out. " + HELP)
            p = a if os.path.isabs(os.path.expanduser(a)) else os.path.join(here, a)
            why = allowed(p)
            if why:
                deny(f"rm -rf {a}: {why}. " + HELP)
