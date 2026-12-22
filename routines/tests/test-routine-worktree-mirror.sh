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
git -C "$T/clone" remote set-url origin "$T/origin.git"
# T-146: runs that start together fetch one at a time, and a fetch that loses a ref race is tried once more
mkdir "$T/shim"; REAL=$(command -v git); export REAL SHIM="$T/shim" ORIGIN="$T/origin.git"
cat >"$T/shim/git" <<'X'
#!/bin/bash
case " $* " in *" fetch --prune "*)
  echo x >>"$SHIM/fetches"
  [ "$(wc -l <"$SHIM/fetches")" -le "${LOSE:-0}" ] && { echo "error: ${WHY:-fetching ref refs/remotes/origin/x failed: incorrect old value provided}" >&2; exit 1; }
  "$REAL" -C "$ORIGIN" update-ref refs/heads/moving "$("$REAL" -C "$ORIGIN" commit-tree -m "$$" -p main "main^{tree}")"   # origin moves before every fetch
  mkdir "$SHIM/busy" 2>/dev/null || echo overlap >>"$SHIM/overlap"; sleep 1; rmdir "$SHIM/busy" 2>/dev/null;; esac
exec "$REAL" "$@"
X
chmod +x "$T/shim/git"
PATH="$T/shim:$PATH" "$RW" mirror "$T/clone" "$T/wt/p1" >"$T/o1" 2>&1 & a=$!
PATH="$T/shim:$PATH" "$RW" mirror "$T/clone" "$T/wt/p2" >"$T/o2" 2>&1 & b=$!
wait $a; ra=$?; wait $b; rb=$?
[ $ra$rb = 00 ] && [ ! -e "$T/shim/overlap" ] && [ -f "$T/wt/p1/f" ] && [ -f "$T/wt/p2/f" ] && [ "$(git -C "$T/mirrors/clone.git" rev-parse origin/moving)" = "$(git -C "$T/origin.git" rev-parse moving)" ] && ok "two runs at once: one fetch at a time" || no "parallel: $ra $rb $(cat "$T/o1" "$T/o2" "$T/shim/overlap" 2>/dev/null)"
for w in "fetching ref refs/remotes/origin/x failed: incorrect old value provided" "cannot lock ref 'refs/remotes/origin/x'"; do
  rm -f "$T/shim/fetches"; rm -rf "$T/wt/q"; LOSE=1 WHY=$w PATH="$T/shim:$PATH" "$RW" mirror "$T/clone" "$T/wt/q" >"$T/out" 2>&1 && [ -f "$T/wt/q/f" ] && ok "tried again: $w" || no "retry: $(cat "$T/out")"
done
rm -f "$T/shim/fetches"; LOSE=9 WHY="Authentication failed" PATH="$T/shim:$PATH" "$RW" mirror "$T/clone" "$T/wt/v" >"$T/out" 2>&1; r=$?
[ $r = 3 ] && [ "$(wc -l <"$T/shim/fetches")" = 1 ] && ok "any other failure: exit 3 after 1 try" || no "1 try r=$r $(wc -l <"$T/shim/fetches")"
exec 8>"$T/mirrors/clone.git.lock"; flock 8; ROUTINE_MIRROR_WAIT=1 "$RW" mirror "$T/clone" "$T/wt/x" >"$T/out" 2>&1 8>&-; r=$?; exec 8>&-
[ $r = 3 ] && grep -q "mirror fetch failed: .*clone.git.lock held" "$T/out" && ok "lock never freed: exit 3 naming the lock" || no "lock wait r=$r $(cat "$T/out")"
rm -f "$T/shim/fetches"; LOSE=9 PATH="$T/shim:$PATH" "$RW" mirror "$T/clone" "$T/wt/u" >"$T/out" 2>&1; r=$?
[ $r = 3 ] && [ "$(wc -l <"$T/shim/fetches")" = 2 ] && grep -q "mirror fetch failed.*incorrect old value" "$T/out" && ok "still failing: exit 3 after 2 tries" || no "2 tries r=$r $(cat "$T/out")"
exit $fail
