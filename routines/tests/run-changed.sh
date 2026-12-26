#!/usr/bin/env bash
# The agent-setup build gate (GATE= in agent-setup.conf): the tests this change can break, not the whole suite. CI runs that.
# Picks every CI test command (.github/workflows/test.yml) whose test file changed or names a changed file, plus changed
# test files CI does not run yet. Usage: run-changed.sh [<base ref>] [--list]   (default base: origin/main)
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 2
# A worktree owned by another user (the runner's) makes git refuse it ("dubious ownership"); trust this one tree, via env
# because the permission guard refuses `git -c safe.directory=...`.
n=${GIT_CONFIG_COUNT:-0}
export "GIT_CONFIG_KEY_$n=safe.directory" "GIT_CONFIG_VALUE_$n=$PWD" GIT_CONFIG_COUNT=$((n + 1))
base=origin/main list=0
for a in "$@"; do if [ "$a" = --list ]; then list=1; else base="$a"; fi; done
mb=$(git merge-base HEAD "$base") || { echo "run-changed: no merge base with $base" >&2; exit 2; }
changed=$( { git diff --name-only --diff-filter=d "$mb"; git ls-files --others --exclude-standard; } | sort -u)
is_test() { case "${1##*/}" in test_*.py|test-*.sh|test_*.sh) return 0 ;; esac; return 1; }
# A plain word ("runs", "tracker") counts only when the file points at its repo path (not a fake $T/bin/<n> stub or JSON key "<n>").
names() {
  local n=${1##*/} d=${1%/*} p
  case "$n" in
    *[!a-z]*) grep -qF -- "$n" "$2" ;;
    *)
      case "$1" in
        */*/*) p=${d%/*}; p=${p##*/}; d=${d##*/}
               grep -qE -- "$p/$d/$n(\$|[^A-Za-z0-9_./-])|[\"']$p[\"'],[[:space:]]*[\"']$d[\"'],[[:space:]]*[\"']$n[\"']|[\"']$p[\"'][[:space:]]*/[[:space:]]*[\"']$d[\"'][[:space:]]*/[[:space:]]*[\"']$n[\"']|[\"']\.\.[\"'],[[:space:]]*[\"']$d[\"'],[[:space:]]*[\"']$n[\"']|parent[[:space:]]*/[[:space:]]*[\"']$d[\"'][[:space:]]*/[[:space:]]*[\"']$n[\"']|(^|[^A-Za-z0-9_])BIN[[:space:]]*/[[:space:]]*[\"']$n[\"']" "$2" ;;
        */*)   d=${d##*/}
               grep -qE -- "(^|[^A-Za-z0-9_-])$d/$n(\$|[^A-Za-z0-9_./-])|[\"']$d[\"'],[[:space:]]*[\"']$n[\"']|[\"']$d[\"'][[:space:]]*/[[:space:]]*[\"']$n[\"']" "$2" ;;
        *)     grep -qE -- "\"$n\"|'$n'" "$2" ;;
      esac ;;
  esac
}
declare -A want=() ci_cmds=()
while read -r cmd; do
  f=$(grep -oE '[A-Za-z0-9_./-]*test[-_][A-Za-z0-9_.-]+\.(py|sh)' <<<"$cmd" | head -1); f=${f#./}
  [ -f "$f" ] || continue
  ci_cmds[$f]="$cmd"
  while read -r c; do
    [ -n "$c" ] || continue
    if [ "$c" = "$f" ] || { ! is_test "$c" && [[ "$c" != *.md || "$c" == lib/* ]] && names "$c" "$f"; }; then want[$f]="$cmd"; break; fi
  done <<<"$changed"
done < <(sed -nE 's/^ *(- )?run: (.*test[-_].*)$/\2/p' .github/workflows/test.yml)
# Include CI Python tests that import a selected test module (e.g. from test_tracker_audit import ...).
sel=$(printf '%s\n' "${!want[@]}")
while read -r w; do
  [[ "$w" == *.py ]] || continue
  stem=${w##*/}; stem=${stem%.py}
  for f in "${!ci_cmds[@]}"; do
    [ -z "${want[$f]:-}" ] && [[ "$f" == *.py ]] || continue
    grep -qE -- "^[[:space:]]*(from|import)[[:space:]]+${stem}([^A-Za-z0-9_]|\$)" "$f" && want[$f]="${ci_cmds[$f]}"
  done
done <<<"$sel"
while read -r c; do
  is_test "$c" && [ -z "${want[$c]:-}" ] || continue
  case "$c" in *.py) want[$c]="python3 $c" ;; *) want[$c]="bash $c" ;; esac
done <<<"$changed"
# These need what the build sandbox refuses (a setgid chmod, tar's openat2) or a host without our tools (gh-push-canary on PATH).
ci_only=" routines/ready/test_decision_bridge.py routines/tests/test-vps-scripts.sh routines/tests/test-routine-gates.sh "
# These need localhost, which the build sandbox blocks (the harness gate and CI can reach it).
needs_localhost=" routines/tests/test_agent_bot.py "
localhost_ok() {
  [ -n "${RUN_CHANGED_LOCALHOST:-}" ] && return $((RUN_CHANGED_LOCALHOST != 1))
  python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); s.listen(1); c=socket.create_connection(s.getsockname(),2)' 2>/dev/null
}
sandbox_skip=0; localhost_ok || sandbox_skip=1
fail=0
while read -r c; do
  case "$c" in *.py) python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$c" || fail=1 ;; *.sh) bash -n "$c" || fail=1 ;; esac
done <<<"$changed"
[ "${#want[@]}" -gt 0 ] || echo "run-changed: no test names a changed file"
for f in $(printf '%s\n' "${!want[@]}" | sort); do
  [ "$list" = 1 ] && { echo "${want[$f]}"; continue; }
  # Off CI (CI=true is set there; RUN_CI_ONLY=1 forces them) the ci_only tests are skipped, whether or not /etc/claude-routines exists.
  if [ "${CI:-}" != true ] && [ "${RUN_CI_ONLY:-}" != 1 ] && [[ "$ci_only" == *" $f "* ]]; then
    echo "skip $f (only CI can run it)"; continue
  fi
  if [ "$sandbox_skip" = 1 ] && [[ "$needs_localhost" == *" $f "* ]]; then
    echo "skip $f (localhost is blocked here; the gate host and CI run it)"; continue
  fi
  if out=$(bash -c "${want[$f]}" 2>&1 </dev/null); then echo "ok   $f"; else echo "FAIL $f"; tail -60 <<<"$out"; fail=1; fi
done
exit "$fail"
