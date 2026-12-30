#!/bin/bash
# account-check against a fake claude per profile and a fake ledger. No network.
# Usage: bash routines/tests/test-account-check.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
export ACCOUNT_CHECK_RETRY_SLEEP=0
mkdir -p "$T/bin"
# fake profile env: the fake claude prints the answer stored for the profile
printf '%s\n' 'claude="$FAKE/bin/claude"; export FAKE_PROFILE=$1' >"$T/env"
printf '%s\n' '#!/bin/bash' 'cat "$FAKE/answer-$FAKE_PROFILE"' '[ ! -f "$FAKE/rc-$FAKE_PROFILE" ] || exit "$(cat "$FAKE/rc-$FAKE_PROFILE")"' >"$T/bin/claude"
printf '%s\n' '#!/bin/bash' 'echo "$*" >>"$FAKE/ledger"' >"$T/bin/runs"
chmod +x "$T/bin/claude" "$T/bin/runs"
echo ok >"$T/answer-main"
printf 'Warning: this sign-in ends between 2026-12-09 and 2026-12-12. Run /login.\nok\n' >"$T/answer-alt"
echo "You've hit your usage limit" >"$T/answer-alt2"
echo "OAuth token has expired. Please run /login" >"$T/answer-x"
echo "Your payment is past due" >"$T/answer-y"
echo "Your organization has disabled Claude subscription access for Claude Code" >"$T/answer-z"
mkdir -p "$T/emptyhome/.claude" "$T/emptyhome/.claude-alt" "$T/emptyhome/.claude-alt2" "$T/emptyhome/.claude-x" "$T/emptyhome/.claude-y" "$T/emptyhome/.claude-z" "$T/emptytok"
export ACCOUNT_CHECK_HOME="$T/emptyhome" ACCOUNT_CHECK_TOKEN_DIR="$T/emptytok" ACCOUNT_CHECK_AGY_USERS="" ACCOUNT_CHECK_AGY_LISTED=""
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
# T-354: fast empty or whitespace-only probe answers classify as failed:limit, not failed:unknown;
# timeouts (124), signal kills (>=128), and non-empty retry answers stay failed:unknown.
: >"$T/answer-empty"
printf '  \n\t\n' >"$T/answer-blank"
echo 1 >"$T/rc-blank"
: >"$T/answer-timedout"
echo 124 >"$T/rc-timedout"
: >"$T/answer-killed"
echo 137 >"$T/rc-killed"
echo "API Error: 529 overloaded_error" >"$T/answer-overloaded"
mkdir -p "$T/emptyhome/.claude-empty" "$T/emptyhome/.claude-blank" "$T/emptyhome/.claude-timedout" "$T/emptyhome/.claude-killed" "$T/emptyhome/.claude-overloaded"
out=$(FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" \
      ACCOUNT_CHECK_PROFILES="empty blank timedout killed overloaded" bash "$HERE/../bin/account-check" 2>&1)
want_empty="empty: signed-in yes, usage NO (window resets within 5 h), billing ok (empty probe answer)
blank: signed-in yes, usage NO (window resets within 5 h), billing ok (empty probe answer)
timedout: no usable answer (overloaded, timeout or killed)
killed: no usable answer (overloaded, timeout or killed)
overloaded: no usable answer (overloaded, timeout or killed)"
[ "$out" = "$want_empty" ] && echo "ok   T-354 empty/blank/timeout/killed lines" || { echo "FAIL T-354 lines:"; echo "$out"; fails=$((fails+1)); }
res=$(grep -oE -- '--account [a-z0-9]+ --model haiku --result [a-z:]+' "$T/ledger" | awk '{print $2, $6}' | tr '\n' ' ')
[ "$res" = "empty failed:limit blank failed:limit timedout failed:unknown killed failed:unknown overloaded failed:unknown " ] && echo "ok   T-354 empty/blank/timeout/killed ledger results" || { echo "FAIL T-354 ledger: $res"; fails=$((fails+1)); }
grep -qF -- '--account empty --model haiku --result failed:limit --why empty probe answer' "$T/ledger" \
  && grep -qF -- '--account timedout --model haiku --result failed:unknown --why timed out (exit 124)' "$T/ledger" \
  && grep -qF -- '--account killed --model haiku --result failed:unknown --why killed (exit 137)' "$T/ledger" \
  && echo "ok   T-354 ledger why" || { echo "FAIL T-354 ledger why: $(cat "$T/ledger")"; fails=$((fails+1)); }
# T-394: a first probe that times out and a second that answers ok is done, not failed:unknown; two timeouts stay failed:unknown.
: >"$T/ledger"
mkdir -p "$T/emptyhome/.claude-flaky" "$T/emptyhome/.claude-dead"
printf '%s\n' 'claude="$FAKE/bin/claude2"; export FAKE_PROFILE=$1' >"$T/env2"
printf '%s\n' '#!/bin/bash' 'n=$(cat "$FAKE/n-$FAKE_PROFILE" 2>/dev/null || echo 0); echo $((n+1)) >"$FAKE/n-$FAKE_PROFILE"' \
  '[ "$FAKE_PROFILE" = flaky ] && [ "$n" = 0 ] && exit 124' '[ "$FAKE_PROFILE" = dead ] && exit 124' 'echo ok' >"$T/bin/claude2"
chmod +x "$T/bin/claude2"
out=$(FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env2" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" \
      ACCOUNT_CHECK_PROFILES="flaky dead" bash "$HERE/../bin/account-check" 2>&1)
want="flaky: signed-in yes, usage yes, billing ok
dead: no usable answer (overloaded, timeout or killed)"
[ "$out" = "$want" ] && [ "$(cat "$T/n-flaky")" = 2 ] && [ "$(cat "$T/n-dead")" = 2 ] \
  && grep -qF -- '--account flaky --model haiku --result done' "$T/ledger" \
  && grep -qF -- '--account dead --model haiku --result failed:unknown --why timed out (exit 124)' "$T/ledger" \
  && echo "ok   T-394 one timeout is retried" || { echo "FAIL T-394: $out"; fails=$((fails+1)); }
# T-394: the unit must outlive three accounts that each time out twice (3 x 270 s = 810 s).
tmo=$(sed -n 's/^TimeoutStartSec=\([0-9]*\)min$/\1/p' "$HERE/../systemd/account-check.service")
[ -n "$tmo" ] && [ $((tmo * 60)) -ge 900 ] && echo "ok   T-394 unit timeout covers the retries" || { echo "FAIL T-394 TimeoutStartSec=${tmo:-?}min"; fails=$((fails+1)); }
: >"$T/ledger"
FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" ACCOUNT_CHECK_PROFILES=main \
  bash "$HERE/../bin/account-check" --no-ledger >/dev/null
[ ! -s "$T/ledger" ] && echo "ok   --no-ledger writes nothing" || { echo "FAIL --no-ledger wrote"; fails=$((fails+1)); }
# T-247: users and profile dirs on the box against the list
mkdir -p "$T/home/.claude-alt" "$T/home/.claude-old" "$T/home/.claude-bak.d" "$T/home/.claude-mt" "$T/tok"
echo '{}' >"$T/home/.claude-alt/.credentials.json"; echo '{}' >"$T/home/.claude-old/.credentials.json"   # old: signed in, not listed
echo '{}' >"$T/home/.claude-bak.d/.credentials.json"                                                    # not a profile name: ignored
# .claude-mt has no credentials and is not listed: nothing to say
printf '%s\n' '#!/bin/bash' 'case "$2" in agy-2|agy-4) echo "{\"state\":\"auth\"}";; *) echo "{\"state\":\"ok\"}";; esac' >"$T/bin/agent-quota"
chmod +x "$T/bin/agent-quota"
echo ok >"$T/answer-main"
out=$(FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" ACCOUNT_CHECK_PROFILES="alt gone" \
      ACCOUNT_CHECK_HOME="$T/home" ACCOUNT_CHECK_TOKEN_DIR="$T/tok" ACCOUNT_CHECK_AGY_USERS="agy-1 agy-2 agy-3 agy-4" ACCOUNT_CHECK_AGY_LISTED="agy-1 agy-2 agy-5" \
      ACCOUNT_CHECK_QUOTA="$T/bin/agent-quota" bash "$HERE/../bin/account-check" --no-ledger 2>&1)
for want in "claude profile old: signed in, not listed in agent-accounts" "agy-3: signed in, not listed in agent-accounts" \
            "agy-2: listed, cannot sign in" "agy-5: listed, no such user on this box" "gone: listed, no profile dir"; do
  printf '%s\n' "$out" | grep -qxF -- "$want" && echo "ok   $want" || { echo "FAIL missing: $want"; echo "$out"; fails=$((fails+1)); }
done
for not in "agy-1:" "agy-4:" "mt" "bak.d" "claude profile alt"; do
  printf '%s\n' "$out" | grep -qF -- "$not" && { echo "FAIL unexpected line for $not"; echo "$out"; fails=$((fails+1)); } || echo "ok   no line for $not"
done
printf '%s\n' "$out" | grep -qiE 'token|secret|\{' && { echo "FAIL output leaks"; fails=$((fails+1)); } || echo "ok   no token text"
# agent-accounts prints one profile per line: every one of them counts as listed
printf '%s\n' '#!/bin/bash' 'printf "%s\n" main alt old' >"$T/bin/agent-accounts"; chmod +x "$T/bin/agent-accounts"
echo ok >"$T/answer-old"
out=$(FAKE=$T PATH="$T/bin:$PATH" ACCOUNT_CHECK_ENV="$T/env" ACCOUNT_CHECK_ROUTINE="$HERE/../bin/claude-routine" AGENT_ACCOUNTS_BIN="$T/bin/agent-accounts" \
      ACCOUNT_CHECK_HOME="$T/home" ACCOUNT_CHECK_TOKEN_DIR="$T/tok" bash "$HERE/../bin/account-check" --no-ledger 2>&1)
printf '%s\n' "$out" | grep -q 'not listed' && { echo "FAIL listed profiles called not listed"; echo "$out"; fails=$((fails+1)); } || echo "ok   a list with one name per line"
[ $fails = 0 ] || exit 1
