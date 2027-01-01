"""The commands a Bash call runs, as parsed words (T-301). token-guard used to match raw command text, so text that only
named a command (a tracker note, a commit message, a heredoc body) was refused like the command itself. Here a call is
split with shlex into simple commands; wrappers (sudo, timeout, env, nohup ...) are stripped; a script fed to a shell
(`bash -c '...'`, `sh <<EOF`) and a `$(...)` substitution are parsed too, as commands of their own. Text passed as data to
any other command (`tracker add --notes "..."`, `cat > f <<EOF`, `gh pr create --body ...`) is never parsed."""
import re, shlex
from collections import namedtuple

PUNCT = set(";&|()")
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
RUNNERS = {"eval", "ssh", "su", "watch", "xargs"}   # their arguments are a command line: a command may sit anywhere in them
LEAD = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}"}
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HD_WORD = re.compile(r"__HD(\d+)__")
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*['\"]?(\w+)['\"]?([^\n]*)\n(?:(.*?)\n)?[ \t]*\1[ \t]*(?:\n|$)", re.S)
OPT_ARGS = {"nice": {"-n"}, "ionice": {"-c", "-n", "-p"}, "setsid": set(), "stdbuf": {"-i", "-o", "-e"}, "xvfb-run": {"-n", "-s", "-f", "-e", "-p", "-w", "--server-args", "--server-num"}, "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t"}, "env": {"-u", "-C", "-S"},
            "timeout": {"-s", "-k", "--signal", "--kill-after"}}   # wrapper -> its options that take a value

# words: the simple command (leading keywords, assignments and wrappers dropped); sep: the token that ended it;
# loops: the variables of the loops it runs in (for f / while read f), so `cat $f` in a loop can be told from a fixed file
Cmd = namedtuple("Cmd", "words sep loops")


def base(word):
    return word.rsplit("/", 1)[-1]


def strip_prefix(w):
    """w without leading wrappers that only run the command after them: sudo, timeout, env, nohup, command, exec, time."""
    w = list(w)
    while w:
        h = base(w[0])
        if h in ("nohup", "command", "exec", "time"):
            w = w[1:]
        elif h == "flock":
            i = 1
            while i < len(w) and w[i].startswith("-") and w[i] != "-c":
                i += 2 if w[i] in ("-w", "-E", "--timeout", "--conflict-exit-code") else 1
            w = ["sh", "-c", w[i + 1]] if i + 1 < len(w) and w[i] == "-c" else w[i + 1:]   # flock FILE CMD / flock -c STRING FILE
        elif h in OPT_ARGS:
            i, shell = 1, False
            while i < len(w) and w[i] != "--" and (w[i].startswith("-") or (h != "timeout" and ASSIGN.match(w[i]))):
                if h == "sudo" and w[i] not in OPT_ARGS[h] and (w[i] in ("--shell", "--login") or re.fullmatch(r"-[A-Za-z]*[si][A-Za-z]*", w[i])):
                    shell = True                       # sudo -s / -i: a shell, and the rest (if any) is its -c string
                i += 2 if w[i] in OPT_ARGS[h] else 1   # an option that takes a value: sudo -u root, timeout -s KILL
            i += 1 if i < len(w) and w[i] == "--" else 0
            w = w[i + (h == "timeout"):]               # timeout: the duration comes before the command
            if shell:
                marks = [x for x in w if HD_WORD.fullmatch(x) or x.startswith("<")]   # a heredoc / here-string is its stdin
                w = [x for x in w if x not in marks]
                w = (["sh", "-c", " ".join(w)] if w else ["sh"]) + marks
        else:
            break
    return w


def subs(word):
    """The command texts of the `$(...)` and backtick substitutions inside one (quoted) word."""
    out, i = [], 0
    while True:
        i = word.find("$(", i)
        if i < 0:
            break
        d, j = 1, i + 2
        while j < len(word) and d:
            d += (word[j] == "(") - (word[j] == ")")
            j += 1
        out.append(word[i + 2:j - 1 if d == 0 else j])
        i = j
    return out + re.findall(r"`([^`]*)`", word)


SSH_ARG = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w"}


def scripts_of(w, bodies, feed):
    """The scripts a command runs: a shell's -c string, else the heredoc bodies and here-strings on it, else what a pipe
    feeds it; the same for ssh (its remote command or stdin) and su -c; eval's arguments."""
    h = base(w[0])
    if h == "eval":
        return [" ".join(w[1:])]
    if h == "su" and any(a in ("-c", "--command") for a in w[:-1]):
        return [w[i + 1] for i, a in enumerate(w[:-1]) if a in ("-c", "--command")]
    if h not in SHELLS and h not in ("ssh", "su"):
        return []
    args, out = w[1:], []
    if h == "ssh":
        i = 0
        while i < len(args) and args[i].startswith("-"):
            i += 2 if args[i] in SSH_ARG else 1
        args = args[i + 1:]                                        # what follows the host
        out = [" ".join(args)] if args else []
    else:
        for i, a in enumerate(w[1:], 1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) and i + 1 < len(w):
                return [w[i + 1]]
    for i, a in enumerate(w):
        if HD_WORD.fullmatch(a):
            out.append(bodies[int(HD_WORD.fullmatch(a).group(1))])
        elif a.startswith("<<<"):                                  # here-string: the text after it is the script
            out.append(a[3:] or (w[i + 1] if i + 1 < len(w) else ""))
    if not out and feed and not [a for a in args if not a.startswith("-")]:
        out = [feed]
    return out


def walk(cmd, base_loops, depth, feed, bodies):
    """The Cmds of cmd in order, scripts and substitutions included; None when cmd does not parse."""
    if depth > 4:
        return []
    text = HEREDOC.sub(lambda m: bodies.append(m.group(3) or "") or f" __HD{len(bodies) - 1}__ {m.group(2)}\n", cmd)
    lex = shlex.shlex(text.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split, lex.commenters = True, ""
    try:
        toks = list(lex)
    except ValueError:
        return None
    out, cur, stack, pipe = [], [], [], None

    def active():
        return frozenset(base_loops).union(*stack)

    def nested(texts, loops):
        for t in texts:
            sub = walk(t, loops, depth + 1, None, bodies)
            if sub is None:
                return False
            out.extend(sub)
        return True

    for t in toks + [";"]:
        if t and set(t) <= PUNCT:
            words, sep, cur = cur, t, []
            if not words:
                continue
            i = 0
            while i < len(words) and words[i] in LEAD:
                i += 1
            kw, w = words[:i], [x.strip("`") for x in words[i:]]
            while w and ASSIGN.match(w[0]):   # `while IFS= read -r f`
                w = w[1:]
            if "while" in kw or "until" in kw:
                r = strip_prefix(w)
                stack.append(frozenset(x for x in r[1:] if not x.startswith("-")) if r[:1] == ["read"] else frozenset())
            if w[:1] in (["for"], ["select"]):
                stack.append(frozenset(w[1:2]))
                w = []
            elif w[:1] == ["done"]:
                if stack:
                    stack.pop()
                w = []
            w = strip_prefix(w)
            loops = active()
            if w:
                out.append(Cmd(w, sep, loops))
            hd = [bodies[int(m.group(1))] for x in w for m in [HD_WORD.fullmatch(x)] if m]
            ok = (not w or nested(scripts_of(w, bodies, pipe), loops)) and nested(
                [s for x in words for s in subs(x)], loops)
            if not ok:
                return None
            pipe = None
            if sep in ("|", "|&") and w:
                pipe = "".join(hd) if hd else " ".join(w[1:]) if base(w[0]) in ("echo", "printf") else None
        elif cur or not ASSIGN.match(t):
            cur.append(t)
        else:
            if not nested(subs(t), active()):
                return None
    return out


def commands(cmd):
    """Every simple command cmd runs (see the module text), or None when cmd does not parse (the caller then judges its text)."""
    return walk(cmd, frozenset(), 0, None, [])


def find(cmds, rx):
    """(the first of cmds that is the command rx names, its words as one line) or None; rx is anchored at the command's
    first word, or searched in a runner's arguments."""
    for c in cmds:
        line = " ".join(x for x in c.words if not HD_WORD.fullmatch(x))
        if (rx.search if base(c.words[0]) in RUNNERS else rx.match)(line):
            return c, line
    return None


def runs(cmds, rx):
    return find(cmds, rx) is not None
