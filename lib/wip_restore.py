"""T-337: give a rebuild the edits that the card's last hand-back saved (refs/wip/...), as uncommitted changes.

build-task calls restore() after it claims. Every doubt answers None, a clean start: that is what happened before.
"""
import re
import subprocess
import sys
from pathlib import Path

# Only hand-backs where the builder ran out of turns, not ones where the edits are the problem.
KEEP_RE = re.compile(r"^(all models exhausted after |4 failed reviews on this card|routing returned step doc"
                     r"|.*? after merging \S+, and the repair round did not hold; last - )", re.S)
DROP = ("diff_too_large:", "outside_files:", "secret:", "weakened_test:", "deleted_test:", "card wrong:", "cannot be reviewed:")

BRIEF = """## Earlier edits in this directory
This directory already holds earlier, unfinished edits for this card (uncommitted). They were sent back because: {why}
Keep what is right and fix the rest."""


def git(wt, *args, patch: bytes = None):
    return subprocess.run(["git", "-C", str(wt), *args], capture_output=True, input=patch)


def said(r) -> str:
    return r.stdout.decode(errors="replace").strip()


def read_marker(task: str, marker: Path):
    """(reason, ref, builders) from this card's own marker, or None when it names no saved edits of this card."""
    try:
        text = marker.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    builders = ""
    if found := re.search(r"\nbuilders: ([\w.,-]+)\n?\Z", text):
        builders, text = found.group(1), text[:found.start()]
    m = re.match(rf"back to the planner: (.*), log [^\n]*?, wip (refs/wip/{re.escape(task)}/[\w-]+)\s*\Z", text, re.S)
    return (m.group(1), m.group(2), [b for b in builders.split(",") if b]) if m else None


def apply(wt, base_branch: str, ref: str, snapshot) -> str:
    """Put `ref`'s edits into the worktree. "" when done, else why not; the worktree is then unchanged."""
    if git(wt, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").returncode != 0:
        return f"{ref} does not exist"
    env, _, now = snapshot(wt)   # what is there already counts, so a second run changes nothing
    Path(env["GIT_INDEX_FILE"]).unlink(missing_ok=True)
    merged = git(wt, "merge-tree", "--write-tree", now, ref)
    if merged.returncode != 0:
        return f"{ref} conflicts with the branch"
    tree = said(merged).splitlines()[0]
    base = said(git(wt, "merge-base", "HEAD", f"origin/{base_branch}")) or "HEAD"
    if tree == said(git(wt, "rev-parse", f"{base}^{{tree}}")):
        return f"{ref} holds nothing the base does not"
    patch = git(wt, "diff", "--binary", "--full-index", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
                "--src-prefix=a/", "--dst-prefix=b/", now, tree)
    if patch.returncode != 0:
        return f"no patch from {ref}"
    if patch.stdout:
        done = git(wt, "apply", "--whitespace=nowarn", patch=patch.stdout)   # all or nothing, and the index stays at HEAD
        if done.returncode != 0:
            return f"{ref} does not apply: {done.stderr.decode(errors='replace').strip()[:200]}"
    return ""


def restore(wt, base_branch: str, task: str, marker: Path, snapshot, has_reviewer):
    """{"brief", "builders"} when the saved edits are in the worktree, else None. has_reviewer(builders) says who may still judge them."""
    found = read_marker(task, marker)
    if not found:
        return None
    why, ref, builders = found
    if why.startswith(DROP) or not KEEP_RE.match(why):
        no = "the reason it was sent back does not keep them"
    elif not builders:
        no = "the marker does not say who built them, so their reviewer could be their author"
    elif not has_reviewer(builders):
        no = f"no reviewer model is left for work by {', '.join(builders)}"
    else:
        try:
            no = apply(wt, base_branch, ref, snapshot)
        except (OSError, RuntimeError, subprocess.SubprocessError, IndexError) as e:
            no = str(e)[:200]
    if no:
        print(f"build-task: clean start, not restoring {ref}: {no}", file=sys.stderr)
        return None
    print(f"build-task: restored edits from {ref}", file=sys.stderr)
    return {"brief": BRIEF.format(why=" ".join(why.split())[:1200]), "builders": builders}
