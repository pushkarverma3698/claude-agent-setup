#!/bin/bash
# Run: ./test-brief-update.sh   (no network, no tokens). T-352: brief-update hook and session-brief outside a repo.
D="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -r "$T"' EXIT
export GIT_CEILING_DIRECTORIES="$T"   # a TMPDIR inside a checkout must not make the temp folders look like repos
H="$D/brief-update"; fail=0
export BRIEF_CACHE="$T/cache.json" BRIEF_STATE_DIR="$T/state" BRIEF_NOW=1800000000
ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }
cache() { # cache <written offset s> <entries json>
  printf '{"written":%s,"since":"36h","entries":%s}' "$((BRIEF_NOW + $1))" "$2" >"$BRIEF_CACHE"; }
E1='{"project":"p1","task":"T-1","status":"Done","pr":"#5","agent":"agy","ts":"2027-01-15T07:30Z","title":"first card"}'
E2='{"project":"p2","task":"T-2","status":"Done","pr":"#6","agent":"claude","ts":"2027-01-15T07:40Z","title":"second card"}'
ev() { printf '{"session_id":"s1","hook_event_name":"%s","source":"%s"}' "$1" "${2:-startup}"; }
run() { out=$(printf '%s' "$1" | python3 "$H"); rc=$?; }
now() { BRIEF_NOW=$1; export BRIEF_NOW; }

cache -60 "[$E1]"
run "$(ev UserPromptSubmit)"; [ $rc -eq 0 ] && echo "$out" | grep -q "first card" && ok "first prompt shows the cache once" || bad "first prompt: rc=$rc out=$out"
now 1800002000; cache -60 "[$E1]"
run "$(ev UserPromptSubmit)"; [ $rc -eq 0 ] && [ -z "$out" ] && ok "unchanged: prints nothing" || bad "unchanged: $out"
now 1800002100; cache -60 "[$E1,$E2]"
run "$(ev UserPromptSubmit)"; [ -z "$out" ] && ok "changed but under 30 min since the last look: throttled" || bad "throttle: $out"
now 1800004000; cache -60 "[$E1,$E2]"
run "$(ev UserPromptSubmit)"
echo "$out" | grep -q "second card" && ! echo "$out" | grep -q "first card" && ok "changed: only the new card" || bad "changed: $out"
run "$(ev UserPromptSubmit)"; [ -z "$out" ] && ok "after printing, the same cards are not repeated" || bad "repeat: $out"
now 1800010000; cache -60 "[$E1,$E2]"
run "$(ev SessionStart compact)"; [ -z "$out" ] && ok "compact event prints nothing itself" || bad "compact: $out"
run "$(ev UserPromptSubmit)"
echo "$out" | grep -q "first card" && echo "$out" | grep -q "second card" && ok "after compaction the next prompt lists all" || bad "after compact: $out"
now 1800020000; cache -4000 "[$E1,$E2]"
python3 - "$BRIEF_STATE_DIR/s1.json" <<'PY'
import json, sys; p = sys.argv[1]; s = json.load(open(p)); s["last"] = 0; json.dump(s, open(p, "w"))
PY
run "$(ev UserPromptSubmit)"; [ "$out" = "brief cache stale" ] && ok "stale cache says so" || bad "stale: $out"
many=$(python3 -c "import json;print(json.dumps([{'project':'p','task':'T-%d'%i,'status':'Done','pr':'#1','agent':'a','ts':'2027-01-15T07:00Z','title':'t'} for i in range(30)]))")
now 1800030000; cache -60 "$many"
run "$(ev SessionStart compact)"; run "$(ev UserPromptSubmit)"
[ "$(echo "$out" | wc -l)" -le 10 ] && echo "$out" | grep -q "more" && ok "capped at 10 lines" || bad "cap: $(echo "$out" | wc -l)"
echo "not json" >"$BRIEF_CACHE"
run "$(ev UserPromptSubmit)"; [ $rc -eq 0 ] && ok "broken cache: exit 0" || bad "broken cache rc=$rc"
rm -f "$BRIEF_CACHE"; now 1800040000; run "$(ev UserPromptSubmit)"; [ -z "$out" ] && ok "no cache (laptop): silent" || bad "no cache: $out"
run "garbage"; [ $rc -eq 0 ] && ok "no cache, bad stdin: exit 0" || bad "no cache rc=$rc"

now 1800050000; cache -60 "[$E1]"; rm -f "$BRIEF_STATE_DIR"/*.json
run "$(printf '{"session_id":"fresh","hook_event_name":"UserPromptSubmit"}')"; echo "$out" | grep -q "first card" && ok "first prompt in a fresh session shows the cache" || bad "fresh: $out"

# session-brief outside a repo that holds clones prints the cache, within 40 lines and 6 s
mkdir -p "$T/work/a/.git" "$T/hooks"; cp "$H" "$T/hooks/"; cp "$D/../session-brief" "$T/hooks/"
cache -60 "[$E1,$E2]"
s=$(date +%s); out=$(printf '{"cwd":"%s"}' "$T/work" | CLAUDE_HOOKS_DIR="$T/hooks" "$T/hooks/session-brief"); rc=$?; e=$(date +%s)
echo "$out" | grep -q "first card" && [ $rc -eq 0 ] && [ $((e - s)) -le 6 ] && [ "$(echo "$out" | wc -l)" -le 40 ] && ok "session-brief in a folder of clones lists the cache" || bad "session-brief: rc=$rc $out"
rm "$BRIEF_CACHE"
out=$(printf '{"cwd":"%s"}' "$T/work" | "$T/hooks/session-brief"); [ $? -eq 0 ] && echo "$out" | grep -q "no cache" && ok "session-brief, dead cache: exit 0 with a note" || bad "dead cache: $out"
mkdir -p "$T/empty"; out=$(printf '{"cwd":"%s"}' "$T/empty" | "$T/hooks/session-brief"); echo "$out" | grep -q "not a git repo" && ! echo "$out" | grep -q "tracker recent" && ok "plain non-repo folder: unchanged" || bad "plain: $out"
exit $fail
