#!/bin/bash
# Token fallback in claude-profile-env and claude-auth-check, against a fake `claude`. No network, no root.
# Usage: bash routines/tests/test-claude-token.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
# Fake claude: token "good" or no token + $T/login_ok -> ok; anything else -> auth error.
cat >"$T/claude" <<EOS
#!/bin/bash
if [ "\${CLAUDE_CODE_OAUTH_TOKEN:-}" = orgoff ]; then echo "Your organization has disabled Claude subscription access for Claude Code · Use an Anthropic API key instead, or ask your admin to enable access"
elif [ -n "\${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then [ "\$CLAUDE_CODE_OAUTH_TOKEN" = good ] && echo ok || echo "Invalid API key · Please run /login"
elif [ -e "$T/login_ok" ]; then echo ok; else echo "OAuth token has expired. Please run /login"; fi
EOS
chmod +x "$T/claude"
sed "s#^claude=.*#claude=$T/claude#" "$HERE/../bin/claude-profile-env" >"$T/penv"
export CLAUDE_TOKEN_DIR="$T/tokens"; mkdir -p "$CLAUDE_TOKEN_DIR"
run() { bash -c "source '$T/penv' $1; $2" 2>/dev/null; }

[ "$(run alt 'echo ${CLAUDE_CODE_OAUTH_TOKEN:-none}')" = none ] && ok "no token file: login used" || bad "no token file"
echo good >"$T/tokens/alt"
[ "$(run alt 'echo ${CLAUDE_CODE_OAUTH_TOKEN:-none}')" = good ] && ok "token file loaded" || bad "token file not loaded"
[ "$(run alt2 'echo ${CLAUDE_CODE_OAUTH_TOKEN:-none}')" = none ] && ok "other profile unaffected" || bad "token leaked to alt2"
echo invalid >"$T/tokens/alt"
r=$(run alt 'profile_token_check; echo "rc=$? tok=${CLAUDE_CODE_OAUTH_TOKEN:-none} no=$CLAUDE_PROFILE_NO_TOKEN"; source '"$T/penv"' alt; echo "resourced=${CLAUDE_CODE_OAUTH_TOKEN:-none}"')
[ "$r" = $'rc=1 tok=none no=alt\nresourced=none' ] && ok "rejected token falls back to login and stays off" || bad "fallback: $r"
echo orgoff >"$T/tokens/alt"
r=$(run alt 'profile_token_check; echo "rc=$? tok=${CLAUDE_CODE_OAUTH_TOKEN:-none}"')
[ "$r" = "rc=1 tok=none" ] && ok "org-disabled token falls back to the login" || bad "org-disabled fallback: $r"
echo invalid >"$T/tokens/alt"
out=$(run alt 'profile_token_check' 2>&1; bash -c "source '$T/penv' alt; profile_token_check" 2>&1)
[[ "$out" != *invalid* ]] && ok "token never printed" || bad "token printed"

# claude-auth-check
chk() { AUTH_CHECK_PROFILE_ENV="$T/penv" AUTH_CHECK_PROFILES="$1" AUTH_CHECK_NOTIFY="$T/notify" AUTH_CHECK_GH_PROBE="$T/ghprobe" bash "$HERE/../bin/claude-auth-check" >/dev/null; }
printf '#!/bin/bash\necho "${FAKE_GH_PROBE:-ok}"; [ "${FAKE_GH_PROBE:-ok}" = ok ] || exit 2\n' >"$T/ghprobe"; chmod +x "$T/ghprobe"
printf '#!/bin/bash\n[ "$1" = --kind ] && { echo "$2" >>%s/kinds; shift 2; }\necho "$1" >>%s/sent\n' "$T" "$T" >"$T/notify"; chmod +x "$T/notify"
touch "$T/login_ok"; echo good >"$T/tokens/alt"; rm -f "$T/sent"
chk "alt alt2"; [ ! -e "$T/sent" ] && ok "healthy: silent" || bad "healthy sent: $(cat "$T/sent")"
rm -f "$T/login_ok"; chk alt; grep -q "alt: its login ended, so phone sessions" "$T/sent" 2>/dev/null && grep -q "send /login alt to the bot" "$T/sent" && ! grep -q "auth login" "$T/sent" && ! grep -q "cannot sign in" "$T/sent" && ok "dead login behind a good token is reported, with the bot command" || bad "dead login hidden: $(cat "$T/sent" 2>/dev/null)"
touch "$T/login_ok"; rm -f "$T/sent"
touch -d "@$(( $(date +%s) - 340*86400 + 60 ))" "$T/tokens/alt"; chk alt; grep -q "alt: token expires in about 25 days" "$T/sent" 2>/dev/null && ok "expiry warning within 30 days" || bad "no expiry warning"
rm -f "$T/sent"; echo invalid >"$T/tokens/alt"; chk alt; grep -q "alt: token rejected" "$T/sent" && ! grep -q invalid "$T/sent" && ok "rejected token reported, value not sent" || bad "rejected: $(cat "$T/sent" 2>/dev/null)"
rm -f "$T/sent" "$T/login_ok" "$T/tokens/alt"; chk alt2; grep -q "alt2: cannot sign in" "$T/sent" && [ "$(wc -l <"$T/sent")" -eq 1 ] && ok "expired login: one line" || bad "login fail: $(cat "$T/sent" 2>/dev/null)"
# GitHub push probe (gh-push-probe): healthy Claude accounts, push refused -> one GitHub line naming /github
touch "$T/login_ok"; echo good >"$T/tokens/alt"; touch "$T/tokens/alt"
for w in email_unverified:"account email is not verified" denied:"pushes are refused (the token" no_token:"not signed in" error:"could not get an answer"; do
  rm -f "$T/sent"; FAKE_GH_PROBE=${w%%:*} chk alt
  [ "$(wc -l <"$T/sent" 2>/dev/null)" -eq 1 ] && grep -q "GitHub: .*${w#*:}.*\. Send /github here\.$" "$T/sent" && ok "push probe ${w%%:*}: one GitHub line" || bad "push probe ${w%%:*}: $(cat "$T/sent" 2>/dev/null)"
done
rm -f "$T/sent" "$T/kinds"; AUTH_CHECK_PROFILE_ENV="$T/penv" AUTH_CHECK_PROFILES=alt AUTH_CHECK_NOTIFY="$T/notify" AUTH_CHECK_GH_PROBE="$T/missing" bash "$HERE/../bin/claude-auth-check" >/dev/null
grep -q "GitHub: the push check could not get an answer" "$T/sent" 2>/dev/null && ok "missing probe is reported, not silent" || bad "missing probe: $(cat "$T/sent" 2>/dev/null)"
[ "$(cat "$T/kinds" 2>/dev/null)" = alert ] && ok "claude-auth-check sends --kind alert" || bad "auth-check kind: $(cat "$T/kinds" 2>/dev/null)"
rm -f "$T/sent" "$T/tokens/alt"
# 2026-12-07: setup-claude-routines empties /etc/claude-routines of files it did not write, which deleted tokens kept inside it.
sync_dir=$(sed -nE 's#^ *for f in (/etc/[a-z-]+)/\*; do \[ -e .*\.new/.*#\1#p' "$HERE/../../setup-claude-routines")
def_dir=$(grep -o 'CLAUDE_TOKEN_DIR:-[^}]*' "$HERE/../bin/claude-profile-env" | cut -d- -f2-)
[ -n "$sync_dir" ] && [ "$(wc -l <<<"$sync_dir")" -eq 1 ] && [ -n "$def_dir" ] && case "$def_dir/" in "$sync_dir"/*) false;; esac && ok "token dir $def_dir is outside the replaced $sync_dir" || bad "token dir $def_dir is inside $sync_dir, which setup-claude-routines replaces"
# Apify (T-173): the token is FounderOS's own and unreadable here, so a recent blocked:access ledger row naming a rejected Apify token
# is one line with the fix; no row, an old row, another cause, or no ledger is silent.
achk() { AUTH_CHECK_PROFILE_ENV="$T/penv" AUTH_CHECK_PROFILES=alt AUTH_CHECK_NOTIFY="$T/notify" AUTH_CHECK_GH_PROBE="$T/ghprobe" AUTH_CHECK_RUNS_FILE="$T/runs.jsonl" bash "$HERE/../bin/claude-auth-check" >/dev/null; }
touch "$T/login_ok"; echo good >"$T/tokens/alt"; touch "$T/tokens/alt"
now=$(date -u +%Y-%m-%dT%H:%M:%S); old=$(date -u -d '3 days ago' +%Y-%m-%dT%H:%M:%S)
row() { printf '{"routine":"founderos-jobs","end":"%s","result":"%s","why":"%s"}\n' "$1" "$2" "$3" >"$T/runs.jsonl"; }
rm -f "$T/sent"; row "$now" blocked:access "Apify job-search token rejected; needs new token and restart"; achk
[ "$(wc -l <"$T/sent" 2>/dev/null)" -eq 1 ] && grep -q "Apify: the token is rejected.*new token.*APIFY_TOKEN.*restart founderos" "$T/sent" && ok "apify row: one line with the fix" || bad "apify row: $(cat "$T/sent" 2>/dev/null)"
rm -f "$T/sent"; row "$old" blocked:access "Apify prod token rejected since 15 Dec"; achk; [ ! -e "$T/sent" ] && ok "old apify row: silent" || bad "old row sent"
rm -f "$T/sent"; row "$now" blocked:access "needs sudo to restart founderos"; achk; [ ! -e "$T/sent" ] && ok "other blocked:access: silent" || bad "other cause sent"
rm -f "$T/sent" "$T/runs.jsonl"; achk; [ ! -e "$T/sent" ] && ok "no ledger: silent" || bad "no ledger sent"
rm -f "$T/tokens/alt"
[ $fails = 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
