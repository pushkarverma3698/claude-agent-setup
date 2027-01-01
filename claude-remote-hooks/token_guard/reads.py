"""VPS-only token limits (2026-10-14: whole-repo `cat` loops, compacted 3x, then re-read the same files;
2026-10-15: 10 docs re-typed into Drive create_file, 159K output tokens to send one email)."""
import json, re, shlex

from .cmdparse import HD_WORD, base, commands, strip_prefix  # noqa: F401  (strip_prefix: the wrappers a read may sit behind)
from .common import MAX_LINES, MAX_TOOL_CHARS, READ_HELP, count_lines, deny

LOOP_HELP = "`cat` in a loop / xargs / -exec prints every file into context. "


def cat_args(words):
    """The file operands of a parsed `cat` (flags and everything from the first redirection on are not)."""
    out = []
    for x in words[1:]:
        if re.match(r"\d*[<>]", x) or HD_WORD.fullmatch(x):
            break
        if not x.startswith("-"):
            out.append(x)
    return out


def read_redirects(words):
    """The files a parsed command reads by `< file` (`cat < $f` reads $f)."""
    out = []
    for i, x in enumerate(words):
        m = re.fullmatch(r"\d*<([^<].*)?", x)
        if m:
            out.append(m.group(1) or (words[i + 1] if i + 1 < len(words) else ""))
    return out


def check_cat(cmd, cwd):
    """T-301: judged on the parsed commands, so `cat` named in a quoted note or a heredoc body is text, not a read. `cat`
    in a loop is refused when an operand uses a loop variable (`for f in ..; do cat $f`, `ls | while read f; do cat $f`);
    a fixed file in a loop is one read. xargs cat and find -exec cat are always refused. A call that does not parse is
    judged as text."""
    cmds = commands(cmd)
    if cmds is None:
        return check_cat_text(cmd, cwd)
    for c in cmds:
        w, h = c.words, base(c.words[0])
        if (h == "xargs" and any(re.search(r"\bcat\b", x) for x in w[1:])) or any(   # also in the script xargs hands a shell
                a in ("-exec", "-execdir", "-ok") and base(b) == "cat" for a, b in zip(w, w[1:])):
            deny(LOOP_HELP + READ_HELP)
        if h == "cat" and c.loops and any(re.search(r"\$\{?(?:%s)(?!\w)" % "|".join(map(re.escape, c.loops)), a)
                                          for a in cat_args(w) + read_redirects(w)):
            deny(LOOP_HELP + READ_HELP)
    for c in cmds:
        args = cat_args(c.words) if base(c.words[0]) == "cat" else []
        if not args or c.sep in ("|", "|&"):
            continue                                  # cat x | grep ... is a filter, not a dump
        if any(ch in a for a in args for ch in "*?["):
            deny(f"`cat {' '.join(c.words[1:1 + len(args)])}` dumps every matching file. " + READ_HELP)
        check_cat_lines(args, cwd)


def check_cat_lines(args, cwd):
    total = 0
    for a in args:
        n = count_lines(a, cwd)
        if n is not None:
            total += n
    if total > MAX_LINES:
        deny(f"`cat` would print {total} lines. " + READ_HELP)


def check_cat_text(cmd, cwd):
    if re.search(r"\bxargs\b[^|;&]*\bcat\b|-exec\s+cat\b|\bfor\b[^;]*;\s*do\b[^;]*\bcat\b|\bwhile\b.*\bdo\b[^;]*\bcat\b", cmd):
        deny(LOOP_HELP + READ_HELP)
    for seg in re.split(r"\|\||&&|;|\n", cmd):
        m = re.search(r"(?:^|\s|\()cat\s+(.*)", seg)
        if not m:
            continue
        rest = m.group(1)
        if re.match(r"\s*(<<|>)", rest):          # heredoc / file write
            continue
        piped = "|" in rest
        args_part = re.split(r"[|<>]", rest)[0]
        try:
            args = [a for a in shlex.split(args_part) if not a.startswith("-")]
        except ValueError:
            args = args_part.split()
        if not args or piped:
            continue                              # cat x | grep … is a filter, not a dump
        if any(c in a for a in args for c in "*?["):
            deny(f"`cat {args_part.strip()}` dumps every matching file. " + READ_HELP)
        check_cat_lines(args, cwd)


def check_ranges(cmd, cwd):
    for a, b in re.findall(r"sed\s+-n\s+['\"]?(\d+),(\d+)p", cmd):
        if int(b) - int(a) > MAX_LINES:
            deny(f"sed range {a},{b} is over {MAX_LINES} lines. Narrow it. " + READ_HELP)
    for seg in re.split(r"\|\||&&|;|\n", cmd):
        for m in re.finditer(r"\b(?:head|tail)\s+-n?\s*\+?(\d+)([^|>]*)(.?)", seg):
            if int(m.group(1)) > MAX_LINES and m.group(3) not in ("|", ">"):
                deny(f"head/tail of {m.group(1)} lines is over {MAX_LINES}. " + READ_HELP)


def check_connector(tool, ti):
    """An mcp__ call: every char of its input is output tokens."""
    size = len(json.dumps(ti))
    if size > MAX_TOOL_CHARS:
        deny(f"{tool} payload is {size} chars; every char is output tokens. Never pass file "
             "contents through a connector. Upload from disk: `rclone copy <file-or-dir> gdrive:<folder>`, "
             "then `rclone link gdrive:<folder>/<file>` and send only the link. Repo code/docs go through git/gh.")


def check_read(ti, cwd):
    """A Read: an explicit limit up to 2 * MAX_LINES, or a file no longer than that."""
    if ti.get("limit"):
        if int(ti["limit"]) > MAX_LINES * 2:
            deny(f"Read limit {ti['limit']} is too big. Use limit <= {MAX_LINES * 2}. " + READ_HELP)
        return
    n = count_lines(ti.get("file_path", ""), cwd)
    if n and n > MAX_LINES * 2:
        deny(f"{ti.get('file_path')} has {n} lines; reading it whole costs ~{n * 12 // 1000}K tokens on "
             "every later call. Pass offset/limit. " + READ_HELP)
