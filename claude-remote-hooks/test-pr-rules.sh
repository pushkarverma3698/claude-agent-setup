#!/usr/bin/env bash
# T-192: session-brief prints the PR base and body rules the guard enforces (token_guard.policy.pr_rules).
set -u
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
fail=0
BH=acme/task-api
printf '{"repos": {"%s": {"bases": ["chore/integration", "main"], "task": "T-NNN", "format": "task-contract.md step 7"}}}' "$BH" >"$T/defaults.json"
export TOKEN_GUARD_DEFAULTS="$T/defaults.json" TOKEN_GUARD_POLICY="$T/no-policy.json"
# T-192: session-brief prints the PR rules up front, from the same policy the guard enforces
HD=$(cd "$(dirname "$0")" && pwd)
pr_rules() { python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from token_guard.policy import pr_rules, slug; r = slug(sys.argv[2]); print(pr_rules(r) if r else "-")' "$HD" "$1"; }
o=$(pr_rules "git@github.com:$BH.git")
grep -q 'target `chore/integration`' <<<"$o" && grep -q "Closes T-NNN" <<<"$o" && grep -q "Risk" <<<"$o" && echo "ok   pr_rules: task repo base and body" || { echo "FAIL pr_rules task repo: $o"; fail=1; }
[ "$(pr_rules https://github.com/someone/other)" = "-" ] && echo "ok   pr_rules: unguarded repo prints nothing" || { echo "FAIL pr_rules unguarded"; fail=1; }
git init -q "$T/brief" && git -C "$T/brief" remote add origin "https://github.com/$BH.git"
o=$(cd "$T/brief" && CLAUDE_HOOKS_DIR="$HD" SESSION_BRIEF_NO_PULL=1 BRIEF_BRAIN_FILE= "$HD/../session-brief" </dev/null 2>&1)
grep -q '^PR rules: .*target `chore/integration`' <<<"$o" && echo "ok   session-brief prints the PR rules" || { echo "FAIL session-brief PR rules: $o"; fail=1; }
exit $fail
