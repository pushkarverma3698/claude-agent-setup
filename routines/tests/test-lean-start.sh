#!/bin/bash
# Run: bash routines/tests/test-lean-start.sh. Runs claude-routine's lean_start block under its real shell options.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); R="$HERE/../bin/claude-routine"; T=$(mktemp -d); trap 'rm -r "$T"' EXIT; fail=0
ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }
sed -n '/^# >>> lean_start/,/^# <<< lean_start/p' "$R" >"$T/block.sh"
[ -s "$T/block.sh" ] || { echo "FAIL no lean_start block in claude-routine"; exit 1; }
mkdir "$T/L" "$T/cfg"
echo '{"mcpServers":{"brain":{"command":"b","env":{"K":"v"}},"browser":{"url":"http://x"}},"projects":{"p":1}}' >"$T/cfg/.claude.json"
run() { # run <MCP_SERVERS>: prints the flags, one per line
  MCP_SERVERS="$1" CLAUDE_CONFIG_DIR="$T/cfg" L="$T/L" name=demo profile=alt bash -c 'set -euo pipefail; . "$1"; lean_start; printf "%s\n" "${lean[@]}"' _ "$T/block.sh" 2>"$T/err"
}
f="$T/L/mcp-demo-alt.json"
out=$(run "") && [ -z "$out" ] && [ ! -e "$f" ] && grep -q 'full start: MCP_SERVERS is not set' "$T/err" && ok "no MCP_SERVERS: a full start, and it says so" || bad "no MCP_SERVERS: $out"
out=$(run "brain")
[ "$(sed -n 1,4p <<<"$out" | tr '\n' ' ')" = "--strict-mcp-config --mcp-config $f --tools " ] && grep -q '^Bash,Read,.*Agent' <<<"$out" && ok "lean flags" || bad "flags: $out"
[ "$(jq -c . "$f")" = '{"mcpServers":{"brain":{"command":"b","env":{"K":"v"}}}}' ] && ok "only the named server is copied" || bad "copy: $(cat "$f")"
[ "$(stat -c %a "$f" 2>/dev/null || stat -f %Lp "$f")" = 600 ] && ok "the copy is private" || bad "the copy is readable by others"
run "brain browser" >/dev/null; [ "$(jq -c '.mcpServers | keys' "$f")" = '["brain","browser"]' ] && ok "two servers" || bad "two servers"
out=$(run "brain nope") && [ -z "$out" ] && grep -q 'full start.*no MCP server nope' "$T/err" && [ ! -e "$f.new" ] && ok "an unknown server: a full start, and it says so" || bad "unknown server: $out $(cat "$T/err")"
grep -q '^start_job "${lean\[@\]}" "\$@"$' "$R" && ok "the job starts with the lean flags" || bad "start_job does not get the lean flags"
exit $fail
