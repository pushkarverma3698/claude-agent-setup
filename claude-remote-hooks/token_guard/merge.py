"""Merges. `gh pr merge` is checked before it runs on the laptop (check_merge_now) and wrapped in a live base,
status and body check on the VPS (guard_merge). Merging without `gh pr merge` skipped every merge check (2026-10-29
audit: `gh api -X PUT .../pulls/90/merge` and the GraphQL mergePullRequest mutation passed with no output, and the
integration branch has no GitHub protection, so this hook is the only gate). Agents already fall back to `gh api`
when a gh subcommand fails."""
import json, os, re, shlex, subprocess, sys

from .common import cwd_remote, deny, repo_flag, repo_of
from .policy import (OPTIONAL, PR_BASES, PROMOTE, RUNNER, STATUS, TASK_LINE_REPOS, body_missing, slug, status_help,
                     status_q, task_format)

API_MERGE_GQL = r"\b(?:mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest)\b"
API_MERGE_HELP = ("; merge with `gh pr merge <n> -R <owner/repo> --squash`, which checks the PR's base, task line and "
                  "required status first")


def api_method(text):
    m = re.search(r"(?<![\w-])(?:-X|--method)(?:\s+|=|(?=[A-Za-z]))['\"]?([A-Za-z]+)", text)
    return m.group(1).upper() if m else "GET"


def api_repo(token, cmd, cwd):
    """The guarded repo a `repos/<token>/...` path names: a literal owner/repo, a `$VAR` set earlier in cmd, or the
    `{owner}/{repo}` placeholders (gh fills them from the cwd's remote); None if the repo is not guarded."""
    t = token.strip("'\"")
    if re.fullmatch(r"[\w.-]+/[\w.-]+", t):
        return slug(t)
    v = re.fullmatch(r"\$\{?(\w+)\}?", t)
    if v:
        a = re.findall(r"(?:^|[\s;&|(])" + v.group(1) + r"=['\"]?([\w.-]+/[\w.-]+)", cmd)
        if a:
            return slug(a[-1])
    return repo_of(cmd, cwd) or next((r for r in PR_BASES if r.lower() in cmd.lower()), None)


def check_local_ci_post(cmd):
    """Only a policy `runner` posts its `status` (e.g. local-ci). Refuse a write to /statuses/ that names it; a read
    that selects it with jq stays allowed (2026-10-30: `--jq '.[] | select(.context=="local-ci")'` was refused)."""
    for seg in re.split(r"&&|\|\||;|\n", cmd):
        ctx = next((c for c in RUNNER if re.search(r"(?<![\w-])" + re.escape(c) + r"(?![\w-])", seg)), None)
        if not ctx or not re.search(r"statuses/", seg):
            continue
        m = re.search(r"(?:-X|--method)[ =]+['\"]?([A-Za-z]+)", seg)
        method = m.group(1).upper() if m else None
        if re.search(r"\bgh\s+api\b", seg):
            fields = re.search(r"(?:^|\s)(?:-f|-F|--field|--raw-field)[ =]*['\"]?(?:state|context)=", seg)
            write = method in ("POST", "PUT", "PATCH") or (method is None and fields)
        elif re.search(r"\bcurl\b", seg):
            write = method in ("POST", "PUT", "PATCH") or (
                method is None and re.search(r"(?:^|\s)(?:-d|--data(?:-raw|-binary|-urlencode)?|--json)\b", seg))
        else:
            continue
        if write:
            run = RUNNER[ctx]
            deny(f"the `{ctx}` status is posted only by {run}, which runs CI on the head: run `{run} <pr>`.")


def check_api_merge(cmd, cwd):
    for m in re.finditer(r"\bgh\s+api\b", cmd):
        tail = cmd[m.start():]
        text = tail
        for f in re.findall(r"(?:=@|--input[ =])['\"]?([^\s'\"]+)", tail):  # a query kept in a file
            try:
                with open(os.path.join(cwd, os.path.expanduser(f)), encoding="utf-8", errors="replace") as fh:
                    text += "\n" + fh.read(20000)
            except OSError:
                pass  # allow-failopen: a file an earlier step writes cannot be read yet; the inline forms stay checked
        if re.search(API_MERGE_GQL, text):  # the mutation names a PR node id, never the repo: refuse everywhere
            deny("a GraphQL merge mutation skips the merge checks" + API_MERGE_HELP)
        method = api_method(tail)
        for repo_tok, route in re.findall(r"repos/(\S+?)/(pulls/\d+/merge\b|merges\b|git/refs/heads/[^\s'\"?]+)", tail):
            repo = api_repo(repo_tok, cmd, cwd)
            if repo is None:
                continue
            if route.startswith("pulls/") and method == "PUT":
                deny(f"`gh api` PUT {route} in {repo} skips the merge checks" + API_MERGE_HELP)
            if route == "merges":
                deny(f"`gh api` repos/.../merges in {repo} merges a branch past the merge checks" + API_MERGE_HELP)
            if route.startswith("git/refs/heads/") and method != "GET" and route[len("git/refs/heads/"):] in PR_BASES[repo]:
                deny(f"`gh api` {method} on the {route.split('/', 3)[3]} ref of {repo} moves the merge base past the merge checks"
                     + API_MERGE_HELP)


def merge_calls(cmd):
    """Each `gh pr merge` as (PR, its own flags): the PR is a number, URL or branch, "" = the current branch's PR;
    the flags run to the next `;`, `&`, `|` or newline."""
    out = []
    for m in re.finditer(r"\bgh\s+pr\s+merge(?:\s+([^\s;&|]+))?([^;&|\n]*)", cmd):
        n = m.group(1) or ""
        out.append(("" if n.startswith("-") else n, f"{n} {m.group(2)}"))
    return out


URL_RX = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/\d+")


def call_target(cmd, cwd, n, args):
    """(the repo as named, its guarded slug or None) for one `gh pr merge`: its PR URL, else its own -R/--repo (T-301:
    was the first -R anywhere in cmd, so a second merge in another repo was judged by the first's), else the remote of
    the dir cmd cds into (or cwd)."""
    u = URL_RX.search(n)
    src = u.group(1) if u else (repo_flag(cmd, args) or cwd_remote(cmd, cwd)).strip()
    return src, slug(src)


def merge_targets(cmd):
    """The PR of each `gh pr merge` (number, URL or branch); "" = the current branch's PR."""
    return [n for n, _ in merge_calls(cmd)]


# A promotion (beta -> main, beta -> production) carries work that already passed the merge base's gate, so a
# session may merge it into a later base: only from a chore/promote-* head, as a merge commit (a squash strands the
# main -> beta sync), pinned to the head it checked. Anything else into a later base stays refused (2026-11-30: the
# ship skill has Claude promote, and this guard refused every promotion merge, so a person had to step in).
PROMOTION_HEAD = "chore/promote-"
PROMOTION_FLAGS = "`--merge --match-head-commit <full head sha>` (never --squash, --rebase, --auto or --admin)"


def promotion_sha(args):
    """The head sha a promotion merge pins, if its flags are --merge plus --match-head-commit <40-hex sha> and no
    other merge method, --auto or --admin; else None."""
    try:
        toks = shlex.split(args)
    except ValueError:
        return None  # allow-failopen: unparsable flags are no promotion, so the merge stays refused
    if not {"--merge", "-m"} & set(toks) or {"--squash", "-s", "--rebase", "-r", "--auto", "--admin"} & set(toks):
        return None
    sha = next((toks[i + 1] for i, t in enumerate(toks[:-1]) if t == "--match-head-commit"), None)
    sha = sha or next((t.split("=", 1)[1] for t in toks if t.startswith("--match-head-commit=")), None)
    return sha if sha and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def promotion_refusal(repo, n, base, head, args):
    """Why a merge into a later base is not a promotion this guard lets through; None when it is one."""
    label = n or "(current branch)"
    if not head.startswith(PROMOTION_HEAD):
        return (f"merge refused: PR {label} in {repo} targets {base} from `{head or 'unknown'}`; only a promotion "
                f"PR from a {PROMOTION_HEAD}* head merges into {base}, everything else into `{PR_BASES[repo][0]}`.")
    if not promotion_sha(args):
        return f"merge refused: promotion PR {label} into {base} merges only with {PROMOTION_FLAGS}."
    return None


# T-154 (founder, 2026-12-14): promotions merge on green CI with no tap. The routine conf's PROMOTE decides who merges a
# promotion: auto = any agent, once every check on the head is done and green (the policy's optional checks aside);
# tap = only the founder's tap on the Telegram card (decision-worker -> pr-automerge, which never passes this hook).
GREEN = ("SUCCESS", "SKIPPED", "NEUTRAL")


def rollup_not_green(rollup, optional=()):
    """The checks of a statusCheckRollup that keep a merge waiting, as "name=state" strings; [] when all are green.
    No checks at all is not green. A CANCELLED run counts only when no later run of the same check exists (as in
    pr-automerge, 2026-12-03)."""
    if not isinstance(rollup, list):
        return ["(could not read the checks)"]
    live = [c for c in rollup if isinstance(c, dict) and (c.get("name") or c.get("context")) not in optional]
    if not live:
        return ["(no checks on the head)"]
    out = []
    for c in live:
        name = c.get("name") or c.get("context") or "?"
        if c.get("__typename") == "StatusContext":
            if c.get("state") != "SUCCESS":
                out.append(f"{name}={(c.get('state') or 'none').lower()}")
            continue
        if c.get("conclusion") == "CANCELLED" and any(
                o is not c and o.get("__typename") != "StatusContext" and o.get("name") == c.get("name")
                and (o.get("workflowName") or "") == (c.get("workflowName") or "")
                and (o.get("startedAt") or "") > (c.get("startedAt") or "") for o in live):
            continue
        if c.get("status") != "COMPLETED" or c.get("conclusion") not in GREEN:
            out.append(f"{name}={(c.get('conclusion') or c.get('status') or 'pending').lower()}")
    return out


def promotion_gate(repo, n, run=None):
    """Why promotion PR n of repo may not merge yet (PROMOTE=tap, or a check not green); None when it may."""
    label = n or "(current branch)"
    if PROMOTE.get(repo) == "tap":
        return (f"merge refused: {repo} has PROMOTE=tap, so the founder merges promotion PR {label} with a tap on its "
                "Telegram card. Set PROMOTE=auto in the routine conf to let agents merge promotions on green CI.")
    args = ["gh", "pr", "view"] + ([n] if n else []) + ["-R", repo, "--json", "statusCheckRollup", "-q",
                                                         ".statusCheckRollup"]
    try:
        rollup = json.loads(subprocess.run(args, **(run or dict(capture_output=True, text=True, timeout=8))).stdout
                            or "null")
    except Exception:
        rollup = None  # allow-failopen: an unreadable rollup is reported as not green below (fail closed)
    red = rollup_not_green(rollup, OPTIONAL.get(repo, ()))
    if red:
        return (f"merge refused: promotion PR {label} in {repo} is not green yet: {', '.join(red[:6])}. "
                f"Wait with `gh pr checks {n} -R {repo} --watch --interval 30`, fix a red, then merge.")
    return None


# A sync (main -> beta) brings a later base back into the merge base after a promotion. Its body names no task, so
# it skips the task-line body check, under the same flags as a promotion (2026-11-30: FounderOS #1392 was refused
# for a missing `Closes T-NNN`, so a person had to merge it).
def sync_refusal(repo, n, head, args):
    """None for a sync this guard lets skip the body check; a reason when the head is a later base with the wrong
    flags; False when the PR is no sync (the body check applies)."""
    if head not in PR_BASES[repo][1:]:
        return False
    if not promotion_sha(args):
        return f"merge refused: sync PR {n or '(current branch)'} from {head} merges only with {PROMOTION_FLAGS}."
    return None


def check_merge_now(cmd, cwd):
    """The laptop's merge guard (--pr-only): read the PR's base before the command runs. No rewrite, so
    the laptop's permission prompts still see the command. Fails closed in a guarded repo."""
    if names_merge_only(cmd):
        return
    for n, margs in merge_calls(cmd):
        u = URL_RX.search(n)
        repo = call_target(cmd, cwd, n, margs)[1]
        if repo not in PR_BASES:
            continue
        args = ["gh", "pr", "view"] + ([n] if n else []) + (["-R", repo] if not u else [])
        run = dict(cwd=cwd if os.path.isdir(cwd) else None, capture_output=True, text=True, timeout=8)
        try:
            out = subprocess.run(args + ["--json", "url,baseRefName,headRefOid", "-q",
                                         '.url+" "+.baseRefName+" "+.headRefOid'], **run).stdout.split()
        except Exception:
            out = []  # allow-failopen: no answer is handled below as a refusal (fail closed)
        base = out[1] if len(out) == 3 else "(unknown: gh could not read the PR)"
        if base in PR_BASES[repo][1:]:
            try:
                head = subprocess.run(args + ["--json", "headRefName", "-q", ".headRefName"], **run).stdout.strip()
            except Exception:
                head = ""  # allow-failopen: an unknown head is no promotion, so the merge is refused
            why = promotion_refusal(repo, n, base, head, margs) or promotion_gate(repo, n, run)
            if why:
                deny(why)
        elif base != PR_BASES[repo][0]:
            deny(f"merge refused: PR {n or '(current branch)'} in {repo} targets {base}; merge only into "
                 f"`{PR_BASES[repo][0]}`.")
        # a promotion carries tasks that already passed this check on their own PRs, and a promotion body names no
        # single task (2026-11-30: FounderOS #1394 had the right flags and was refused for a missing `Closes T-NNN`)
        sync = False
        if repo in TASK_LINE_REPOS and base == PR_BASES[repo][0]:
            try:
                head = subprocess.run(args + ["--json", "headRefName", "-q", ".headRefName"], **run).stdout.strip()
            except Exception:
                head = ""  # allow-failopen: an unknown head is no sync, so the body check applies
            why = sync_refusal(repo, n, head, margs)
            if why:
                deny(why)
            sync = why is None
        if repo in TASK_LINE_REPOS and base not in PR_BASES[repo][1:] and not sync:
            try:
                body = subprocess.run(["gh", "pr", "view", out[0], "--json", "body", "-q", ".body"], **run).stdout
            except Exception:
                body = ""  # allow-failopen: no answer is a refusal (fail closed)
            missing = body_missing(repo, body)
            if missing:
                deny(f"merge refused: PR {n or '(current branch)'} body lacks: {'; '.join(missing)}. "
                     f"Fix it with `gh pr edit {out[0]} --body-file <file>` first." + task_format(repo))
        if repo in STATUS:
            rs = re.sub(r"^https://github\.com/|/pull/\d+$", "", out[0])
            try:
                ci = subprocess.run(["gh", "api", f"repos/{rs}/commits/{out[2]}/status", "-q",
                                     status_q(STATUS[repo])], **run).stdout.strip()
            except Exception:
                ci = ""  # allow-failopen: no answer is a refusal (fail closed)
            if ci != "success":
                deny(f"merge refused: PR {n or '(current branch)'} head {out[2][:7]} has {STATUS[repo]}="
                     f"{ci or 'none'}; {status_help(repo, n)}.")


def guard_merge(cmd, cwd, hook_file):
    """Prefix `gh pr merge` with a live base check: refuse unless the PR targets its repo's merge base.
    hook_file is token-guard.py itself: the wrapper pipes each PR body to `hook_file --check-body`."""
    if names_merge_only(cmd):
        return None
    calls = merge_calls(cmd)
    nums = [n for n, _ in calls]
    if not nums or "token-guard: merge refused" in cmd:
        return None
    targets = [call_target(cmd, cwd, n, a) for n, a in calls]
    if all(src for src, _ in targets) and not any(repo for _, repo in targets):
        return None  # known repos, none guarded (the design pack, scripts): nothing to check
    # each merge is viewed in its own repo: -R <its repo>, or none for a PR URL (which names it)
    rflags = [f" -R {repo}" if repo and not URL_RX.search(n) else
              f" -R {src}" if re.fullmatch(r"[\w.-]+/[\w.-]+", src) and not URL_RX.search(n) else ""
              for (n, _), (src, repo) in zip(calls, targets)]
    me = f"{shlex.quote(sys.executable)} {shlex.quote(hook_file)}"
    ok = "|".join(f'*/{r}/pull/*" {b[0]}"' for r, b in PR_BASES.items())
    guarded = "|".join(f"*/{r}/pull/*" for r in PR_BASES)
    # a later base gets through only for a promotion: --merge pinned to a sha (read here from the command) and a
    # chore/promote-* head (read live); any other merge falls to the refusal below
    later = "|".join(f'*/{r}/pull/*" {b}"' for r, bs in PR_BASES.items() for b in bs[1:])
    promo = lambda n, a, rflag: (
        f'{later}) _p=$(gh pr view {n}{rflag} --json headRefName -q .headRefName); case "$_p" in {PROMOTION_HEAD}*) ;; '
        f'*) _ok=0; echo "token-guard: merge refused: PR {n} targets ${{_b##* }} from ${{_p:-unknown}}; only a '
        f'{PROMOTION_HEAD}* head merges there" >&2 ;; esac; _r=${{_b#https://github.com/}}; '
        f'{me} --check-promotion "${{_r%%/pull/*}}" {shlex.quote(n)} >&2 || _ok=0 ;; ') if later and promotion_sha(a) else ""
    # the body check is the hook's body_missing(), so the wrapper and the laptop apply the same rule
    # a later base skips the body check (a promotion; anything else there is already refused by the base check)
    # and a sync (head = a later base, promotion flags) skips it too
    chk = lambda n, r, rflag: f'gh pr view {n}{rflag} --json body -q .body | {me} --check-body {r} {n} >&2 || _ok=0'
    synced = lambda n, r, rflag: (f'_p=$(gh pr view {n}{rflag} --json headRefName -q .headRefName); case "$_p" in '
                                  f'{"|".join(PR_BASES[r][1:])}) ;; *) {chk(n, r, rflag)} ;; esac') if PR_BASES[r][1:] else chk(n, r, rflag)
    body = lambda n, a, rflag: (f"{later}) ;; " if later else "") + "".join(
        f'*/{r}/pull/*) {synced(n, r, rflag) if promotion_sha(a) else chk(n, r, rflag)} ;; ' for r in TASK_LINE_REPOS)
    status = lambda n: "".join(
        f'*/{r}/pull/*) _r=${{_b#https://github.com/}}; '
        f'_c=$(gh api "repos/${{_r%%/pull/*}}/commits/$_h/status" -q \'{status_q(c)}\'); [ "$_c" = success ] || '
        f'{{ _ok=0; echo "token-guard: merge refused: PR {n} head ${{_h:0:7}} has {c}=${{_c:-none}}; '
        f'{status_help(r, n)}" >&2; }} ;; '
        for r, c in STATUS.items())
    checks = "".join(
        f'_v=$(gh pr view {n}{rflag} --json url,baseRefName,headRefOid -q \'.url+" "+.baseRefName+" "+.headRefOid\') '
        f'|| _ok=0; _h=${{_v##* }}; _b=${{_v% *}}; '
        f'case "$_b" in {ok}) ;; {promo(n, a, rflag)}{guarded}|"") _ok=0; echo "token-guard: merge refused: PR {n} targets '
        f'${{_b##* }}; merge only into the repo\'s merge base (the first base in routine-policy.json)" >&2 ;; esac; '
        f'case "$_b" in {status(n)}esac; '
        f'case "$_b" in {body(n, a, rflag)}esac; '
        for (n, a), rflag in zip(calls, rflags))
    return f"_ok=1; {checks}[ \"$_ok\" = 1 ] && {{ {cmd}\n}}"


# T-96 (2026-12-08): a routine session has one merge path, `pr-automerge <n> -R <owner/repo>`, which checks CI and the
# PR body itself and says what is missing. A direct merge from a routine worktree is refused outright. The command is
# split into shell words first, so a merge named inside a quoted string (a commit message, a grep) is not a merge.
ROUTINE_ROOT = os.environ.get("TOKEN_GUARD_ROUTINE_ROOT") or "/home/claude-agent/work/wt"
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "\n"}


def command_words(cmd):
    """Each simple command in cmd as its list of words (env assignments dropped); None when cmd does not parse."""
    cmd = re.sub(r"<<-?\s*['\"]?(\w+)['\"]?(.*?)\n.*?\n\s*\1\s*(?:\n|$)", r"\2\n", cmd, flags=re.S)  # heredoc bodies are text
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    try:
        toks = list(lex)
    except ValueError:
        return None
    out, cur = [], []
    for t in toks + [";"]:
        if t in SEPARATORS:
            if cur:
                out.append(cur)
            cur = []
        elif cur or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            cur.append(t)
    return out


def is_merge(words):
    w = [x for x in words if x not in ("command", "exec", "sudo", "-n")]
    if w[:3] == ["gh", "pr", "merge"]:
        return True
    if w[:2] == ["gh", "api"]:
        rest = " ".join(w[2:])
        return bool(re.search(r"pulls/\d+/merge\b|/merges\b|" + API_MERGE_GQL, rest))
    return False


def check_routine_merge(cmd, cwd):
    root = ROUTINE_ROOT.rstrip("/") + "/"
    if not (cwd.rstrip("/") + "/").startswith(root):
        return
    words = command_words(cmd)
    if words is None:
        return  # allow-failopen: an unparsable command is left to the other rules
    if any(is_merge(w) for w in words) or not names_merge_only(cmd):
        deny("a routine session merges only through `pr-automerge <n> -R <owner/repo>`: it checks CI and the PR "
             "body and merges, or prints exactly what is missing.")


def names_merge_only(cmd):
    """True when `gh pr merge` appears in cmd only as text (a commit message, a heredoc, a grep), never as a command.
    T-96: the merge checks wrapped every command that named a merge, so writing about one was refused."""
    words = command_words(cmd)
    if words is None:
        return False
    for w in words:
        if any(w[i:i + 3] == ["gh", "pr", "merge"] for i in range(len(w))):
            return False  # as separate words anywhere: sudo -u x gh pr merge, timeout 60 gh pr merge, ...
        if w[0].rsplit("/", 1)[-1] in RUNS_TEXT and any(MERGE_RX.search(x) for x in w):
            return False  # bash -c '...', ssh host '...', eval: the text runs as a command
        if any(("$(" in x or "`" in x) and MERGE_RX.search(x) for x in w):
            return False  # a command substitution runs it
    return True


MERGE_RX = re.compile(r"\bgh\s+pr\s+merge\b")
RUNS_TEXT = {"bash", "sh", "zsh", "dash", "eval", "ssh", "xargs", "su", "sudo", "env", "timeout", "nohup", "watch"}
