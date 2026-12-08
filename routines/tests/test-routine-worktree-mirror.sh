#!/bin/bash
# routine-worktree mirror (T-97): runs start from a bare mirror, so a dirty shared clone does not stop them. Local repos only.
set -uo pipefail
RW="$(cd "$(dirname "$0")" && pwd)/../bin/routine-worktree"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export ROUTINE_WT_ROOT="$T/wt" ROUTINE_MIRRORS="$T/mirrors" GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
fail=0; ok() { echo "ok  $1"; }; no() { echo "FAIL $1"; fail=1; }
git init -q --bare -b main "$T/origin.git"
git clone -q "$T/origin.git" "$T/seed" 2>/dev/null; echo v1 >"$T/seed/f"; git -C "$T/seed" add f; git -C "$T/seed" commit -qm v1
git -C "$T/seed" push -q origin main; git -C "$T/seed" checkout -qb beta; echo beta >"$T/seed/f"; git -C "$T/seed" commit -qam b; git -C "$T/seed" push -q origin beta
git clone -q "$T/origin.git" "$T/clone"
echo stray-edit >"$T/clone/f"; echo junk >"$T/clone/pr-258-body.md"   # the shared clone is dirty
"$RW" mirror "$T/clone" "$T/wt/r" >"$T/out" 2>&1 && [ "$(cat "$T/wt/r/f")" = v1 ] && ok "dirty clone: run starts from origin's default branch" || no "dirty clone: $(cat "$T/out")"
[ ! -e "$T/wt/r/pr-258-body.md" ] && ok "stray file not in the worktree" || no "stray file leaked"
[ "$(git -C "$T/wt/r" rev-parse --path-format=absolute --git-common-dir)" = "$T/mirrors/clone.git" ] && ok "worktree belongs to the mirror" || no "common dir"
git -C "$T/mirrors/clone.git" worktree remove -f "$T/wt/r"
"$RW" mirror "$T/clone" "$T/wt/r" beta >"$T/out" 2>&1 && [ "$(cat "$T/wt/r/f")" = beta ] && ok "base beta, mirror reused" || no "beta: $(cat "$T/out")"
[ "$(git -C "$T/clone" status --porcelain | wc -l)" = 2 ] && ok "shared clone untouched" || no "clone changed"
git -C "$T/clone" remote set-url origin "$T/missing.git"
"$RW" mirror "$T/clone" "$T/wt/s" >"$T/out" 2>&1; r=$?
[ $r = 3 ] && grep -q "mirror fetch failed" "$T/out" && ok "fetch failure: exit 3 with git's error" || no "fetch failure r=$r $(cat "$T/out")"
exit $fail
