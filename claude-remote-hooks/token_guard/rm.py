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
RM = ("rm", "/bin/rm", "/usr/bin/rm")
FEEDERS = ("xargs", "-exec", "-execdir", "-ok", "-okdir")  # rm gets its paths at run time
SHELLS = {"bash", "sh", "zsh", "dash"}
SEP = set("();<>|&\n")
HELP = ("rm -rf is allowed only on scratch: /tmp/<name> or /var/tmp/<name> (e.g. /tmp/x-$$), and node_modules, .next "
        "or dist inside a .claude/worktrees/<name> worktree, as literal paths (no variables but $$, no `..`, no "
        "xargs or find -exec). Anything else: delete the exact files without -rf, `npm cache clean --force` for "
        "~/.npm, or report it to the founder.")


HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*(['\"]?)(\w+)\1[^\n]*\n(.*?)(?:^[ \t]*\2[ \t]*$|\Z)", re.S | re.M)


def tokens(cmd):
    """Shell words and operators; a newline is an operator; heredoc bodies are data, so they are dropped."""
    cmd = HEREDOC.sub(lambda m: m.group(0)[:m.start(3) - m.start(0)], cmd.replace("$$", "1"))
    lex = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&")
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
    """(operator before, words) per simple command; a redirect op swallows its target (and a fd number before it).
    `(` and `)` come through as their own operator with no words, so the caller can scope a subshell's cd."""
    seg, skip, op = [], False, ""
    for t in toks:
        if set(t) <= SEP:
            if ("<" in t or ">" in t) and not set(t) & set("()"):
                if seg and seg[-1].isdigit():
                    seg.pop()
                skip = True
                continue
            if seg:
                yield op, seg
            seg, op = [], t
            if "(" in t or ")" in t:
                yield t, []
            continue
        if skip:
            skip = False
            continue
        seg.append(t)
    if seg:
        yield op, seg


def rm_args(seg):
    """(args, how) for the first rm word in this command: how is 'cmd', or 'unknown' when xargs or find -exec
    supplies its paths. Any rm word counts, so wrappers (timeout -s KILL 30, nice -n 5, env -i) cannot hide it."""
    for k, t in enumerate(seg):
        if t.lstrip("\\") in RM:
            return seg[k + 1:], ("unknown" if any(x in FEEDERS or os.path.basename(x) == "xargs" for x in seg[:k])
                                 else "cmd")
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


ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
VARREF = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def job_tmp():
    """The session's own scratch dir, $CLAUDE_JOB_DIR/tmp, or None."""
    j = os.environ.get("CLAUDE_JOB_DIR", "")
    return os.path.realpath(os.path.join(j, "tmp")) if os.path.isabs(j) else None


def assigned(seg, env):
    """Record `V=/tmp/name` words of a plain assignment command into env; a value with `$`, a backtick or a
    substitution is recorded as None so a later use is refused."""
    words = seg[1:] if seg and seg[0] in ("export", "local", "declare", "typeset", "readonly") else seg
    if not words or not all(ASSIGN.match(w) for w in words):
        return
    for w in words:
        k, v = ASSIGN.match(w).groups()
        env[k] = None if any(c in v for c in "`") else VARREF.sub(lambda m: env.get(m.group(1) or m.group(2)) or "\0", v)


def expand(arg, env):
    """Replace $V / ${V} by the /tmp value assigned in this same command, and $CLAUDE_JOB_DIR by its value."""
    def sub(m):
        n = m.group(1) or m.group(2)
        if n in env and env[n]:
            return env[n]
        if n == "CLAUDE_JOB_DIR" and os.path.isabs(os.environ.get(n, "")):
            return os.environ[n]
        return m.group(0)
    return VARREF.sub(sub, arg)


def allowed(path):
    """None if path is scratch, else why not."""
    if "\0" in path:
        return "a variable or command substitution (only $$ is allowed)"
    jt = job_tmp()
    if jt and ".." not in path.split("/") and not any(c in path for c in "$`*?["):
        real = os.path.realpath(path)
        if real.startswith(jt + "/") and len(real) > len(jt) + 1:
            return None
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
    here, stack, prev_cd, env = cwd, [], False, {}
    for op, seg in segments(toks):
        if "(" in op and not seg:
            stack.append(here); continue
        if ")" in op and not seg:
            here = stack.pop() if stack else None; continue
        if prev_cd and op == "||":
            here = None  # the cd may have failed: rm then runs where it started
        assigned(seg, env)
        base = os.path.basename(seg[0])
        prev_cd = base in ("cd", "pushd")
        if prev_cd:
            d = seg[1] if len(seg) > 1 else "~"
            here = None if ("$" in d or d == "-" or here is None and not d.startswith(("/", "~"))) else \
                os.path.join(here or "/", os.path.expanduser(d))
            continue
        if base in SHELLS and "-c" in seg and depth < 3:
            k = seg.index("-c")
            if k + 1 < len(seg):
                check_rm(seg[k + 1], here, depth + 1)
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
            a = expand(a, env)
            if not os.path.isabs(os.path.expanduser(a)) and here is None:
                deny(f"rm -rf {a}: relative to a directory this guard cannot work out. " + HELP)
            p = a if os.path.isabs(os.path.expanduser(a)) else os.path.join(here, a)
            why = allowed(p)
            if why:
                deny(f"rm -rf {a}: {why}. " + HELP)
