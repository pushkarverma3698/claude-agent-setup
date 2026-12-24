#!/bin/bash
# Run: bash routines/tests/test-history-scrub.sh. T-137: history-scrub rewrites a MIRROR of a repo (never the original),
# drops claude.ai/code/session links and listed paths from all history, rescans, and pushes only on --push + FOUNDER_APPROVED_PUSH=1.
HERE="$(cd "$(dirname "$0")" && pwd)"; BIN="$HERE/../bin/history-scrub"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
[ -x "$BIN" ] || { echo "FAIL history-scrub missing"; exit 1; }
git init -q -b main "$T/src"; cd "$T/src"
echo a >a; echo secret >leak.env; git add a leak.env
git commit -qm "first" -m "body" -m "Claude-Session: https://claude.ai/code/session_01AAA"
git rm -q leak.env; echo b >b; git add b
git commit -qm "second: see https://claude.ai/code/session_01BBB for context"
git branch side
git update-ref refs/pull/1/head "$(git rev-parse HEAD~1)"
cd "$T"
mkdir "$T/fake" "$T/fakedirty"
printf '#!/bin/sh\nexit 0\n' >"$T/fake/gitleaks"; printf '#!/bin/sh\nexit 1\n' >"$T/fakedirty/gitleaks"; chmod +x "$T"/fake*/gitleaks
before=$(git -C src rev-parse main)
bash "$BIN" --source "$T/src" --work "$T/w" --path leak.env >"$T/out" 2>&1; rc=$?
ok "dry run exits 0" '[ $rc = 0 ]'
ok "original repo untouched" '[ "$(git -C src rev-parse main)" = "$before" ]'
ok "no session link left in any ref of the mirror" '! git -C w log --all --format=%B | grep -q "claude.ai/code/session"'
ok "listed path gone from all history" '[ -z "$(git -C w log --all --format=%H -- leak.env)" ]'
ok "pull refs dropped, old commits unreachable" '[ -z "$(git -C w for-each-ref refs/pull)" ] && [ -z "$(git -C w rev-list --all --objects | grep leak.env)" ]'
ok "real content and other branch kept" 'git -C w show main:a | grep -qx a && git -C w rev-parse --verify -q side >/dev/null'
ok "commit subjects and bodies kept" 'git -C w log main --format=%s | grep -q "^first$" && git -C w log main --format=%s | grep -q "^second: see"'
ok "dry run never pushes" 'grep -q "dry run" "$T/out"'
bash "$BIN" --source "$T/src" --work "$T/w2" --push >"$T/out2" 2>&1; rc=$?
ok "--push without FOUNDER_APPROVED_PUSH=1 refused" '[ $rc != 0 ] && grep -q FOUNDER_APPROVED_PUSH "$T/out2"'
ok "refused run left the source unchanged" '[ "$(git -C src rev-parse main)" = "$before" ]'
bash "$BIN" --source "$T/src" --work "$T/w3" --push --remote "$T/dest.git" >/dev/null 2>&1; rc=$?
git init -q --bare "$T/dest.git"
ok "--push needs the approval variable even with a remote" '[ $rc != 0 ] && [ -z "$(git -C dest.git for-each-ref)" ]'
FOUNDER_APPROVED_PUSH=1 PATH="$T/fakedirty:$PATH" bash "$BIN" --source "$T/src" --work "$T/w5" --push --remote "$T/dest.git" >/dev/null 2>&1; rc=$?
ok "gitleaks findings stop the push" '[ $rc = 4 ] && [ -z "$(git -C dest.git for-each-ref)" ]'
NOGL=$(dirname "$(command -v git)"); mkdir "$T/bin"; ln -s "$(command -v git)" "$T/bin/git"; for c in bash sed awk grep dirname mkdir ls cat; do ln -s "$(command -v $c)" "$T/bin/$c" 2>/dev/null; done
FOUNDER_APPROVED_PUSH=1 PATH="$T/bin" "$(command -v bash)" "$BIN" --source "$T/src" --work "$T/w6" --push --remote "$T/dest.git" >/dev/null 2>&1; rc=$?
ok "missing gitleaks stops the push" '[ $rc = 5 ] && [ -z "$(git -C dest.git for-each-ref)" ]'
(cd "$T" && FOUNDER_APPROVED_PUSH=1 PATH="$T/fake:$PATH" bash "$BIN" --source "$T/src" --work "$T/w4" --push --remote dest.git >"$T/out4" 2>&1); rc=$?
bash "$BIN" --source "$T/src" --work "$T/w7" --path "it's.env" >/dev/null 2>&1; rc7=$?
ok "a path with a quote does not break the rewrite" '[ $rc7 = 0 ]'
ok "approved push (relative remote) sends clean history" '[ $rc = 0 ] && ! git -C dest.git log --all --format=%B | grep -q "claude.ai/code/session" && git -C dest.git rev-parse --verify -q side >/dev/null'
exit $fail
