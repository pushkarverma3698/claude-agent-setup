#!/bin/bash
# account-check against a fake claude per profile and a fake ledger. No network.
# Usage: bash routines/tests/test-account-check.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
mkdir -p "$T/bin"
# fake profile env: the fake claude prints the answer stored for the profile
printf '%s\n' 'claude="$FAKE/bin/claude"; export FAKE_PROFILE=$1' >"$T/env"
printf '%s\n' '#!/bin/bash' 'cat "$FAKE/answer-$FAKE_PROFILE"' >"$T/bin/claude"
printf '%s\n' '#!/bin/bash' 'echo "$*" >>"$FAKE/ledger"' >"$T/bin/runs"
chmod +x "$T/bin/claude" "$T/bin/runs"
echo ok >"$T/answer-main"
printf 'Warning: this sign-in ends between 2026-12-09 and 2026-12-12. Run /login.\nok\n' >"$T/answer-alt"
echo "You've hit your usage limit" >"$T/answer-alt2"
echo "OAuth token has expired. Please run /login" >"$T/answer-x"
echo "Your payment is past due" >"$T/answer-y"
echo "Your organization has disabled Claude subscription access for Claude Code" >"$T/answer-z"
out=$(FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" \
      ACCOUNT_CHECK_PROFILES="main alt alt2 x y z" bash "$HERE/../bin/account-check" 2>&1)
want="main: signed-in yes, usage yes, billing ok
alt: signed-in yes, usage yes, billing ok, sign-in ends 2026-12-09
alt2: signed-in yes, usage NO (window resets within 5 h), billing ok
x: signed-in NO (run /login), usage ?, billing ?
y: signed-in yes, usage ?, billing PAST DUE
z: unusable: the organization disabled Claude subscription access (/login does not fix it)"
[ "$out" = "$want" ] && echo "ok   one line per account" || { echo "FAIL lines:"; echo "$out"; fails=$((fails+1)); }
res=$(grep -oE -- '--account [a-z0-9]+ --model haiku --result [a-z:]+' "$T/ledger" | awk '{print $2, $6}' | tr '\n' ' ')
[ "$res" = "main done alt done alt2 failed:limit x failed:auth y failed:billing z failed:auth " ] && echo "ok   ledger results" || { echo "FAIL ledger: $res"; fails=$((fails+1)); }
: >"$T/ledger"
FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" ACCOUNT_CHECK_PROFILES=main \
  bash "$HERE/../bin/account-check" --no-ledger >/dev/null
[ ! -s "$T/ledger" ] && echo "ok   --no-ledger writes nothing" || { echo "FAIL --no-ledger wrote"; fails=$((fails+1)); }
[ $fails = 0 ] || exit 1
