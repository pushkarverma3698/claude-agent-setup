#!/bin/bash
# routine-worktree add (T-66): a clone whose core.hooksPath is relative (husky's .husky/_, gitignored, made by `npm install`
# in the clone only) gives its worktrees the same hooks, so a bad commit message fails at commit time, not in CI.
set -uo pipefail
RW="$(cd "$(dirname "$0")" && pwd)/../bin/routine-worktree"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export ROUTINE_WT_ROOT="$T/wt" GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
export GIT_CONFIG_GLOBAL="$T/gitconfig"; : >"$GIT_CONFIG_GLOBAL"
fail=0; ok() { echo "ok  $1"; }; no() { echo "FAIL $1"; fail=1; }
mk() { # mk <dir>: a clone with one commit on main
  git init -q -b main "$1"; echo v1 >"$1/f"; git -C "$1" add f; git -C "$1" commit -qm 'chore: v1'
}
# 1. husky-style clone: tracked .husky/commit-msg, generated (gitignored) .husky/_ runner, relative core.hooksPath
mk "$T/c"
mkdir -p "$T/c/.husky/_"
printf '#!/bin/sh\n# stand-in for commitlint --edit "$1"\ngrep -Eq "^(feat|fix|chore)(\\(.+\\))?: " "$1" || { echo "subject-empty / type-empty [commitlint]" >&2; exit 1; }\n' >"$T/c/.husky/commit-msg"
printf '#!/bin/sh\nexec sh -e "$(dirname "$(dirname "$0")")/$(basename "$0")" "$@"\n' >"$T/c/.husky/_/commit-msg"
printf '*\n' >"$T/c/.husky/_/.gitignore"; chmod +x "$T/c/.husky/_/commit-msg"
git -C "$T/c" add .husky/commit-msg; git -C "$T/c" commit -qm 'chore: husky'
git -C "$T/c" config core.hooksPath .husky/_
git -C "$T/c" commit -q --allow-empty -m 'bad subject' 2>/dev/null && no "clone itself should reject (fixture broken)" || ok "clone rejects a bad subject"
"$RW" add "$T/c" "$T/wt/b1" feat/t1-x main >"$T/out" 2>&1 || no "add: $(cat "$T/out")"
git -C "$T/wt/b1" commit -q --allow-empty -m 'bad subject' 2>"$T/err" && no "worktree accepted a bad subject" || { grep -q commitlint "$T/err" && ok "worktree rejects a bad subject with the rule name" || no "no rule name: $(cat "$T/err")"; }
git -C "$T/wt/b1" commit -q --allow-empty -m 'feat(x): good subject' 2>"$T/err" && ok "worktree accepts a good subject" || no "good subject refused: $(cat "$T/err")"
[ -z "$(git -C "$T/wt/b1" status --porcelain)" ] && ok "linked hooks dir is not an untracked file" || no "dirty: $(git -C "$T/wt/b1" status --porcelain)"
"$RW" add "$T/c" "$T/wt/b1" feat/t1-x main >"$T/out" 2>&1; # rerun: the worktree has an unpushed commit, so add refuses
"$RW" add "$T/c" "$T/wt/b2" feat/t2-x main >"$T/out" 2>&1 && [ -L "$T/wt/b2/.husky/_" ] && ok "second worktree linked too" || no "b2: $(cat "$T/out")"
# 2. no repo hooks (core.hooksPath unset, or a global absolute one): add changes nothing and commits pass
mk "$T/p"
"$RW" add "$T/p" "$T/wt/p1" feat/t3-x main >"$T/out" 2>&1 || no "plain add: $(cat "$T/out")"
git -C "$T/wt/p1" commit -q --allow-empty -m 'bad subject' && ok "repo without hooks: commit unaffected" || no "plain repo commit refused"
mkdir -p "$T/global"; git config --global core.hooksPath "$T/global"
"$RW" add "$T/p" "$T/wt/p2" feat/t4-x main >"$T/out" 2>&1 && [ -z "$(ls -A "$T/wt/p2" | grep -v '^\(\.git\|f\)$')" ] && ok "global absolute hooksPath: nothing linked" || no "global: $(ls -A "$T/wt/p2")"
exit $fail
