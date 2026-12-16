#!/bin/bash
# Account probe in claude-routine: probe_verdict and the sign-in-ends notice. No network, no root.
# Usage: bash routines/tests/test-claude-probe.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
# Only the functions under test, cut from the script (it runs a whole routine at top level).
fn() { sed -n "/^$1() {/,/^}/p" "$HERE/../bin/claude-routine"; }
{ fn probe_verdict; fn signin_warn; } >"$T/fns"
grep -q '^probe_verdict() {' "$T/fns" && grep -q '^signin_warn() {' "$T/fns" || { echo "FAIL functions not found"; exit 1; }
source "$T/fns"

W=$'Warning: this sign-in ends between 2026-12-09 and 2026-12-12. Run /login to stay signed in.\n\nok'
v() { [ "$(probe_verdict "$2")" = "$3" ] && ok "$1 -> $3" || bad "$1: got $(probe_verdict "$2"), want $3"; }
v "sign-in warning then ok" "$W" ok
v "ok" "ok" ok
v "Ok. with trailing blank line" $'Ok.\n\n' ok
v "empty" "" retry
v "rate limit" "You've hit your usage limit" limit
v "expired login" "OAuth token has expired. Please run /login" auth
v "past due" "Your payment is past due" billing
v "organization disabled access" "Your organization has disabled Claude subscription access for Claude Code · Use an Anthropic API key instead, or ask your admin to enable access" auth
v "ok inside a sentence" "token ok but expired" retry
# claude-routine runs under set -euo pipefail; an empty or warning-only answer must not abort it.
r=$(bash -c 'set -euo pipefail; source "$1"; v=$(probe_verdict ""); ans=""; L=$2; signin_warn main; echo "$v"' _ "$T/fns" "$T") && [ "$r" = retry ] && ok "set -e: empty answer does not abort" || bad "set -e abort: $r"

# signin_warn: one notice per account per day across routines, the warning line logged, nothing when absent.
L="$T/cache"; mkdir -p "$L"
notify() { printf '%s\n--\n' "$1" >>"$T/sent"; }
label_of() { echo "Main"; }; now_ist() { echo 10:00; }
ans=$W; out=$(signin_warn main)
[[ "$out" == "warn main: Warning: this sign-in ends between 2026-12-09 and 2026-12-12."* ]] && ok "warning logged" || bad "log: $out"
grep -q "run /login for the Main account" "$T/sent" && ok "notice sent" || bad "no notice"
name=other signin_warn main >/dev/null; signin_warn main >/dev/null
[ "$(grep -c '^--$' "$T/sent")" = 1 ] && ok "one notice per account per day" || bad "notices: $(grep -c '^--$' "$T/sent")"
signin_warn alt >/dev/null; [ "$(grep -c '^--$' "$T/sent")" = 2 ] && ok "other account gets its own notice" || bad "alt not notified"
rm -f "$T/sent"; ans=ok; out=$(signin_warn main); [ -z "$out" ] && [ ! -e "$T/sent" ] && ok "no warning: silent" || bad "silent: $out"
# The selection loop calls signin_warn after every probe and still starts on an ok account.
grep -q '^  signin_warn "\$p"$' "$HERE/../bin/claude-routine" && ok "selection loop warns per account" || bad "signin_warn not called in the loop"
# An org-disabled account is skipped as auth, but gets no per-routine "run /login" Telegram (a login does not fix it).
grep -q 'probe_why" != auth ] || \[\[ "${ans,,}" == \*"organization has disabled"\* \]\] || ! once_today "auth-' "$HERE/../bin/claude-routine" \
  && ok "org-disabled: no /login Telegram" || bad "org-disabled auth notice not suppressed"
[ $fails = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
