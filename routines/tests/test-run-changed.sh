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

# A changed bin/runs selects the test that names it, not one that only has "runs" as a dir name (T-285).
mkdir -p routines/bin
printf 'x\n' > routines/bin/runs
printf 'import os; os.path.join(d, "runs")\n' > routines/tests/test_dirname.py
printf 'R = "routines/bin/runs"\n' > routines/tests/test_names_runs.py
printf '    - run: python3 routines/tests/test_dirname.py\n    - run: python3 routines/tests/test_names_runs.py\n' > .github/workflows/test.yml
printf 'import os; os.path.join(H, "..", "bin", "runs")\n' > routines/tests/test_join.py
printf 'R = BIN / "runs"\n' > routines/tests/test_pathlib.py
printf '    - run: python3 routines/tests/test_join.py\n    - run: python3 routines/tests/test_pathlib.py\n' >> .github/workflows/test.yml
git -c user.email=a@b -c user.name=t add -A && git -c user.email=a@b -c user.name=t commit -qm two && git update-ref refs/remotes/origin/main HEAD
printf 'y\n' >> routines/bin/runs
out=$(bash routines/tests/run-changed.sh --list 2>&1)
grep -q "test_names_runs.py" <<<"$out"; ok $? "test naming bin/runs not selected: $out"
grep -q "test_join.py" <<<"$out"; ok $? "os.path.join(.., \"bin\", \"runs\") test not selected: $out"
grep -q "test_pathlib.py" <<<"$out"; ok $? "BIN / \"runs\" test not selected: $out"
grep -q "test_dirname.py" <<<"$out"; ok $((! $?)) "test with only a \"runs\" dir name selected: $out"

# test-pr-automerge.sh's exit trap must clean a dir holding a read-only file without prompting (T-285).
trapcmd=$(sed -n '7p' "$here/routines/tests/test-pr-automerge.sh" | sed -E "s/.*trap '(.*)' EXIT.*/\1/")
d=$(mktemp -d /tmp/x-rc-XXXXXX); : >"$d/taps.jsonl"; chmod 444 "$d/taps.jsonl"
if [ ! -t 0 ]; then :; fi
T=$d timeout 10 script -qec "bash -c '$trapcmd'" /dev/null </dev/null >/dev/null 2>&1; [ ! -e "$d" ]; ok $? "pr-automerge exit trap left the dir or hung: $trapcmd"
rm -rf "$d"

echo "test-run-changed: $pass passed, $bad failed"; [ "$bad" = 0 ]
