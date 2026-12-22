#!/usr/bin/env bash
# run-changed.sh: works in a tree git calls "dubious"; skips ci_only and localhost tests where they cannot run.
set -uo pipefail
here=$(cd "$(dirname "$0")/../.." && pwd)
t=$(mktemp -d /tmp/x-rc-XXXXXX); trap 'rm -rf "$t"' EXIT
pass=0; bad=0
ok() { if [ "$1" = 0 ]; then pass=$((pass+1)); else bad=$((bad+1)); echo "FAIL: $2"; fi; }
mkdir -p "$t/routines/tests" "$t/.github/workflows"
cp "$here/routines/tests/run-changed.sh" "$t/routines/tests/"
: > "$t/.github/workflows/test.yml"
cd "$t" && git init -q -b main && git -c user.email=a@b -c user.name=t add -A && git -c user.email=a@b -c user.name=t commit -qm base && git update-ref refs/remotes/origin/main HEAD
printf 'exit 1\n' > routines/tests/test-vps-scripts.sh
printf 'import sys; sys.exit(1)\n' > routines/tests/test_agent_bot.py
printf 'exit 0\n' > routines/tests/test-fine.sh

out=$(env -u CI GIT_TEST_ASSUME_DIFFERENT_OWNER=1 RUN_CHANGED_LOCALHOST=0 bash routines/tests/run-changed.sh 2>&1); rc=$?
ok "$rc" "dubious tree, ci_only and localhost skipped: exit $rc: $out"
grep -q "dubious" <<<"$out"; ok $((! $?)) "dubious ownership leaked: $out"
grep -q "skip routines/tests/test-vps-scripts.sh" <<<"$out"; ok $? "ci_only not skipped off CI: $out"
grep -q "skip routines/tests/test_agent_bot.py" <<<"$out"; ok $? "localhost test not skipped: $out"
grep -q "ok   routines/tests/test-fine.sh" <<<"$out"; ok $? "plain test not run: $out"

out=$(CI=true RUN_CHANGED_LOCALHOST=1 bash routines/tests/run-changed.sh 2>&1); rc=$?
[ "$rc" != 0 ]; ok $? "CI must run ci_only and localhost tests and fail: $out"
grep -q "FAIL routines/tests/test-vps-scripts.sh" <<<"$out"; ok $? "ci_only not run on CI: $out"

echo "test-run-changed: $pass passed, $bad failed"; [ "$bad" = 0 ]
