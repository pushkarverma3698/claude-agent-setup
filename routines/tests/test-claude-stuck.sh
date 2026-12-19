#!/usr/bin/env bash
# test-claude-stuck.sh: claude-stuck turns a Notification hook payload into one claude-notify line, once an hour per session and type.
set -u
here=$(cd "$(dirname "$0")" && pwd); stuck=$here/../bin/claude-stuck
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"; : >"$tmp/sent"
printf '#!/bin/bash\necho "$*" >>"%s/sent"\n' "$tmp" >"$tmp/bin/claude-notify"; chmod +x "$tmp/bin/claude-notify"
export PATH="$tmp/bin:$PATH" XDG_CACHE_HOME="$tmp/cache"
fail=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }
run() { printf '%s' "$1" | "$stuck"; }
lines() { wc -l <"$tmp/sent" | tr -d ' '; }
payload() { printf '{"session_id":"%s","cwd":"/srv/work/demo-repo","hook_event_name":"Notification","notification_type":"%s","message":"%s"}' "$1" "$2" "${3:-Claude needs your permission to use Bash}"; }

for t in permission_prompt elicitation_dialog elicitation_url_dialog agent_needs_input quota_auto_resume_disabled quota_auto_resume_stale; do
  : >"$tmp/sent"; run "$(payload "s-$t" "$t")"
  [ "$(lines)" = 1 ] && grep -q "demo-repo" "$tmp/sent" && grep -q "needs your permission" "$tmp/sent" && ok "$t sends one line" || bad "$t sends one line"
done
: >"$tmp/sent"; run "$(payload s-dup permission_prompt)"; run "$(payload s-dup permission_prompt)"
[ "$(lines)" = 1 ] && ok "same session and type twice in an hour sends once" || bad "dedupe"
run "$(payload s-dup elicitation_dialog)"
[ "$(lines)" = 2 ] && ok "another type in the same session still sends" || bad "other type"
find "$tmp/cache/claude-stuck" -type f -exec touch -t 202001010000 {} +
run "$(payload s-dup permission_prompt)"
[ "$(lines)" = 3 ] && ok "sends again after an hour" || bad "after an hour"
: >"$tmp/sent"; run "$(payload s-idle idle_prompt)"
[ "$(lines)" = 0 ] && ok "idle_prompt sends nothing" || bad "idle_prompt"
run '{"notification_type":"permission_prompt"}'; run 'not json'; run '{}'
[ "$(lines)" = 1 ] && ok "missing session or message fields do not crash (one line for the partial payload)" || bad "missing fields ($(lines))"
: >"$tmp/sent"; tr='{"session_id":"s-link","cwd":"/x/y","notification_type":"permission_prompt","message":"m","session_url":"https://claude.ai/code/session_abc"}'
run "$tr"; grep -q "https://claude.ai/code/session_abc" "$tmp/sent" && ok "carries the session link when the payload has one" || bad "link"
grep -q -- "^--kind alert " "$tmp/sent" && ok "claude-stuck passes --kind alert" || bad "kind: $(cat "$tmp/sent")"
exit $fail
