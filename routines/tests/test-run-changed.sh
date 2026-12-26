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

# T-285: plain-word files (runs, tracker) match real repo paths and their test importers, not fake $T/bin stubs or JSON keys.
rm -f routines/tests/test-vps-scripts.sh routines/tests/test_agent_bot.py routines/tests/test-fine.sh
mkdir -p routines/bin routines/ready
: > routines/bin/tracker
: > routines/bin/runs
printf 'import os\nTRACKER = os.path.join(ROOT, "routines", "bin", "tracker")\n' > routines/tests/test_real_tracker.py
printf 'import os\nTRACKER = os.path.join(HERE, "..", "bin", "tracker")\n' > routines/ready/test_real_rel.py
printf 'from test_real_tracker import Helper\n' > routines/tests/test_imports_real.py
printf 'cat >"$T/bin/tracker" <<EOS\nEOS\n' > routines/tests/test-fake-tracker.sh
printf 'x = {"tracker": "acme/tracker/tasks.csv"}\n' > routines/tests/test_dict_tracker.py
printf 'RUNS = BIN / "runs"\n' > routines/tests/test_real_runs.py
printf 'cat >"$T/bin/runs" <<EOS\nEOS\n' > routines/tests/test-fake-runs.sh
cat > .github/workflows/test.yml <<'YAML'
      - run: python3 routines/tests/test_real_tracker.py
      - run: python3 routines/ready/test_real_rel.py
      - run: python3 routines/tests/test_imports_real.py
      - run: bash routines/tests/test-fake-tracker.sh
      - run: python3 routines/tests/test_dict_tracker.py
      - run: python3 routines/tests/test_real_runs.py
      - run: bash routines/tests/test-fake-runs.sh
YAML
git -c user.email=a@b -c user.name=t add -A && git -c user.email=a@b -c user.name=t commit -qm fixtures && git update-ref refs/remotes/origin/main HEAD

echo "# change" >> routines/bin/tracker
out=$(bash routines/tests/run-changed.sh --list 2>&1); rc=$?
ok "$rc" "tracker --list exit $rc: $out"
grep -q "test_real_tracker.py" <<<"$out"; ok $? "tracker: missing real tracker test: $out"
grep -q "test_real_rel.py" <<<"$out"; ok $? "tracker: missing relative bin/tracker test: $out"
grep -q "test_imports_real.py" <<<"$out"; ok $? "tracker: missing importer of tracker test: $out"
grep -q "test-fake-tracker.sh" <<<"$out"; ok $((! $?)) "tracker: matched fake \$T/bin/tracker stub: $out"
grep -q "test_dict_tracker.py" <<<"$out"; ok $((! $?)) "tracker: matched JSON key \"tracker\": $out"

git checkout -q -- routines/bin/tracker
echo "# change" >> routines/bin/runs
out=$(bash routines/tests/run-changed.sh --list 2>&1); rc=$?
ok "$rc" "runs --list exit $rc: $out"
grep -q "test_real_runs.py" <<<"$out"; ok $? "runs: missing real runs test: $out"
grep -q "test-fake-runs.sh" <<<"$out"; ok $((! $?)) "runs: matched fake \$T/bin/runs stub: $out"

# T-285: test-pr-automerge.sh exit trap must remove chmod-444 taps.jsonl without prompting on a tty.
python3 - "$here/routines/tests/test-pr-automerge.sh" <<'PY'
import os, pty, re, select, shutil, sys, tempfile, time
src = open(sys.argv[1]).read()
m = re.search(r"trap '([^']+)' EXIT", src)
assert m, "no EXIT trap found"
trap_cmd = m.group(1)
d = tempfile.mkdtemp(prefix="x-am-trap-")
p = os.path.join(d, "taps.jsonl")
open(p, "w").write("{}\n")
os.chmod(p, 0o444)
pid, fd = pty.fork()
if pid == 0:
    os.environ["T"] = d
    os.execvp("bash", ["bash", "-c", trap_cmd])
buf, t0 = b"", time.time()
rc = None
while time.time() - t0 < 3:
    r, _, _ = select.select([fd], [], [], 0.1)
    if fd in r:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            chunk = b""
        if chunk:
            buf += chunk
            continue
    wp, st = os.waitpid(pid, os.WNOHANG)
    if wp:
        rc = os.waitstatus_to_exitcode(st)
        break
if rc is None:
    os.kill(pid, 9)
    os.waitpid(pid, 0)
exists = os.path.exists(d)
if exists:
    os.chmod(p, 0o644)
    shutil.rmtree(d, ignore_errors=True)
assert rc == 0 and not exists, f"trap prompted or failed: rc={rc} exists={exists} out={buf.decode(errors='replace')!r}"
PY
ok $? "test-pr-automerge.sh EXIT trap removes chmod-444 file without prompting"

# T-285: test_script_and_rules_line_limits still caps builder-rules.md (<=25) but does not cap review-pr/build-task length.
python3 - "$here" <<'PY'
import importlib.util, pathlib, sys, tempfile, unittest
repo = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("tbt_check", repo / "routines" / "tests" / "test_build_task.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
with tempfile.TemporaryDirectory() as td:
    td = pathlib.Path(td)
    long_py = td / "long.py"
    long_py.write_text("# line\n" * 1000)
    ok_rules = td / "ok_rules.md"
    ok_rules.write_text("rule\n" * 18)
    bad_rules = td / "bad_rules.md"
    bad_rules.write_text("rule\n" * 26)

    mod.REVIEW_PR, mod.BUILD_TASK, mod.BUILDER_RULES = long_py, long_py, ok_rules
    r1 = unittest.TextTestRunner(stream=open("/dev/null", "w")).run(
        unittest.TestSuite([mod.BuildTaskTest("test_script_and_rules_line_limits")])
    )
    assert r1.wasSuccessful(), f"long scripts failed line limit check: {r1.failures} {r1.errors}"

    mod.BUILDER_RULES = bad_rules
    r2 = unittest.TextTestRunner(stream=open("/dev/null", "w")).run(
        unittest.TestSuite([mod.BuildTaskTest("test_script_and_rules_line_limits")])
    )
    assert not r2.wasSuccessful(), "builder-rules.md > 25 lines must still fail"
PY
ok $? "test_script_and_rules_line_limits caps builder-rules.md only, not review-pr/build-task"

echo "test-run-changed: $pass passed, $bad failed"; [ "$bad" = 0 ]
