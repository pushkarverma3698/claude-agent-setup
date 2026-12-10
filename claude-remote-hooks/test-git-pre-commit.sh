#!/usr/bin/env bash
# Tests for git-pre-commit, the global pre-commit hook (core.hooksPath) that runs gitleaks on staged changes (T-74).
# Runs against the real gitleaks when one is on PATH or in GITLEAKS_BIN; the stub cases run everywhere.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
HOOK="$HERE/git-pre-commit"
REAL_GITLEAKS="${GITLEAKS_BIN:-$(command -v gitleaks || true)}"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
fail=0
pass=0
check() { # check <name> <expected exit> <actual exit>
  if [ "$2" = "$3" ]; then pass=$((pass + 1)); else echo "FAIL: $1 (expected exit $2, got $3)"; fail=$((fail + 1)); fi
}

# A fake key, built at runtime so this file holds no key-shaped literal.
FAKE_KEY="AKIA""Z7Q3VJ5XKRT2WN4H"

newrepo() { # newrepo <dir>: an empty repo whose hooks dir is the one under test
  git init -q "$1"
  git -C "$1" config user.email t@example.invalid
  git -C "$1" config user.name t
  git -C "$1" config core.hooksPath "$T/hooks"
}
mkdir -p "$T/hooks" "$T/bin"
cp "$HOOK" "$T/hooks/pre-commit"
chmod +x "$T/hooks/pre-commit"

# Stub gitleaks: exit 1 when the staged diff holds the fake key, records its arguments.
cat >"$T/bin/gitleaks" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$STUB_LOG"
git diff --cached | grep -q 'AKIA' && { echo "stub: leak found" >&2; exit 1; }
exit 0
EOF
chmod +x "$T/bin/gitleaks"
export STUB_LOG="$T/stub.log"

# 1. stub: clean commit passes, leak is refused
newrepo "$T/r1"
echo hello >"$T/r1/a.txt"
git -C "$T/r1" add a.txt
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r1" commit -qm clean 2>/dev/null
check "stub clean commit passes" 0 $?
printf 'aws_key = "%s"\n' "$FAKE_KEY" >"$T/r1/config.py"
git -C "$T/r1" add config.py
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r1" commit -qm leak 2>/dev/null
check "stub leak is refused" 1 $?
grep -q -- '--staged' "$STUB_LOG"
check "hook passes --staged" 0 $?
grep -q -- '--redact' "$STUB_LOG"
check "hook passes --redact" 0 $?

# 2. the repo's .gitleaks.toml is passed as --config when present
: >"$STUB_LOG"
git -C "$T/r1" reset -q
rm "$T/r1/config.py"
printf '[extend]\nuseDefault = true\n' >"$T/r1/.gitleaks.toml"
git -C "$T/r1" add .gitleaks.toml
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r1" commit -qm cfg 2>/dev/null
check "commit with config passes" 0 $?
grep -q -- "--config $T/r1/.gitleaks.toml" "$STUB_LOG"
check "repo .gitleaks.toml passed as --config" 0 $?

# 3. no gitleaks installed: the commit goes through with a warning (CI is the gate)
newrepo "$T/r3"
printf 'aws_key = "%s"\n' "$FAKE_KEY" >"$T/r3/config.py"
git -C "$T/r3" add config.py
out=$(PATH=/usr/bin:/bin GITLEAKS_BIN="$T/nope" git -C "$T/r3" commit -qm leak 2>&1)
check "missing gitleaks does not block" 0 $?
case "$out" in *"gitleaks not installed"*) r=0 ;; *) r=1 ;; esac
check "missing gitleaks warns" 0 "$r"

# 4. the repo's own pre-commit runs after the scan, and its exit code wins
newrepo "$T/r4"
printf '#!/bin/sh\necho own-ran >>"%s"\nexit 3\n' "$T/own.log" >"$T/r4/.git/hooks/pre-commit"
chmod +x "$T/r4/.git/hooks/pre-commit"
echo x >"$T/r4/b.txt"
git -C "$T/r4" add b.txt
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r4" commit -qm own 2>/dev/null
check "own hook failure blocks" 1 $?
grep -q own-ran "$T/own.log"
check "own hook ran" 0 $?
printf '#!/bin/sh\nexit 0\n' >"$T/r4/.git/hooks/pre-commit"
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r4" commit -qm own 2>/dev/null
check "own hook success passes" 0 $?

# 5. a leak stops the commit before the repo's own hook runs
: >"$T/own.log"
printf '#!/bin/sh\necho own-ran >>"%s"\nexit 0\n' "$T/own.log" >"$T/r4/.git/hooks/pre-commit"
printf 'k = "%s"\n' "$FAKE_KEY" >"$T/r4/c.py"
git -C "$T/r4" add c.py
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r4" commit -qm leak 2>/dev/null
check "leak blocks before own hook" 1 $?
[ ! -s "$T/own.log" ]
check "own hook skipped after a leak" 0 $?

# 6. in a linked worktree the common dir's own hook is found
git -C "$T/r4" reset -q
rm "$T/r4/c.py"
git -C "$T/r4" worktree add -q "$T/r4wt" -b wt 2>/dev/null
echo y >"$T/r4wt/d.txt"
git -C "$T/r4wt" add d.txt
GITLEAKS_BIN="$T/bin/gitleaks" git -C "$T/r4wt" commit -qm wt 2>/dev/null
check "worktree commit passes" 0 $?
grep -q own-ran "$T/own.log"
check "worktree runs the common dir's own hook" 0 $?

# 7. real gitleaks, with the shared .gitleaks.toml: leak refused, the same key under tests/ allowed, clean passes
if [ -n "$REAL_GITLEAKS" ] && [ -x "$REAL_GITLEAKS" ]; then
  newrepo "$T/r7"
  cp "$HERE/../.gitleaks.toml" "$T/r7/.gitleaks.toml"
  echo hello >"$T/r7/a.txt"
  git -C "$T/r7" add .gitleaks.toml a.txt
  GITLEAKS_BIN="$REAL_GITLEAKS" git -C "$T/r7" commit -qm clean 2>/dev/null
  check "real: clean commit passes" 0 $?
  mkdir -p "$T/r7/tests"
  printf 'aws_key = "%s"\n' "$FAKE_KEY" >"$T/r7/tests/fixture.py"
  git -C "$T/r7" add tests/fixture.py
  GITLEAKS_BIN="$REAL_GITLEAKS" git -C "$T/r7" commit -qm fixture 2>/dev/null
  check "real: key under tests/ is allowlisted" 0 $?
  printf 'aws_key = "%s"\n' "$FAKE_KEY" >"$T/r7/config.py"
  git -C "$T/r7" add config.py
  out=$(GITLEAKS_BIN="$REAL_GITLEAKS" git -C "$T/r7" commit -qm leak 2>&1)
  check "real: leak is refused" 1 $?
  case "$out" in *"$FAKE_KEY"*) r=1 ;; *) r=0 ;; esac
  check "real: key is redacted in the output" 0 "$r"
  # personal data: an Indian mobile number with +91 and a UPI id are refused; bare digits and emails are not
  git -C "$T/r7" reset -q
  rm "$T/r7/config.py"
  pd() { # pd <name> <expected exit> <line>
    printf '%s\n' "$3" >"$T/r7/notes.md"
    git -C "$T/r7" add notes.md
    GITLEAKS_BIN="$REAL_GITLEAKS" git -C "$T/r7" commit -qm pd >/dev/null 2>&1
    check "real: $1" "$2" $?
    git -C "$T/r7" reset -q
  }
  pd "+91 mobile number is refused" 1 "call me on +91""-9000000001"
  pd "+91 mobile number without separator is refused" 1 "whatsapp +91""9000000002"
  pd "UPI id is refused" 1 "pay to someone.test""@okaxis please"
  pd "UPI id on ybl is refused" 1 "upi: shop123""@ybl"
  pd "UPI id ending a sentence is refused" 1 "pay to shop123""@ybl."
  pd "bare 10-digit number passes" 0 "order 9000000003 shipped"
  pd "plain email passes" 0 "mail t@example.invalid"
  pd "email on a bank domain passes" 0 "mail support@paytm.com or care@sbi.co.in"
else
  echo "skip: real gitleaks cases (no gitleaks on PATH or in GITLEAKS_BIN)"
fi

echo "git-pre-commit: $pass passed, $fail failed"
[ "$fail" = 0 ]
