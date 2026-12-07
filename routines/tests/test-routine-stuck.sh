#!/bin/bash
# Runs the start_job block of routines/bin/claude-routine against a fake claude: ok, stuck then ok, stuck twice, refused.
# No network, no tokens. Usage: bash routines/tests/test-routine-stuck.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
sed -n '/^# >>> start_job/,/^# <<< start_job/p' "$HERE/../bin/claude-routine" >"$T/block.sh"
[ -s "$T/block.sh" ] || { echo "FAIL start_job block not found"; exit 1; }
# fake claude: STUCK_FIRST=<n> makes the first n started jobs report the startup dialog; REFUSE_AT=<n> refuses the n-th start
cat >"$T/claude" <<'EOS'
#!/bin/bash
cnt=$(cat "$FAKE/starts" 2>/dev/null || echo 0)
case "$1" in
  --bg) cnt=$((cnt+1)); echo "$cnt" >"$FAKE/starts"; echo "start $cnt" >>"$FAKE/log"
        [ "${REFUSE_AT:-0}" != "$cnt" ] || { echo refused; exit 1; }
        mkdir -p "$CLAUDE_CONFIG_DIR/jobs/j$cnt"
        d=""; [ "$cnt" -gt "${STUCK_FIRST:-0}" ] || d="stuck on a startup dialog"
        printf '{"detail":"%s"}' "$d" >"$CLAUDE_CONFIG_DIR/jobs/j$cnt/state.json"; echo "backgrounded j$cnt" ;;
  agents) printf '[{"kind":"background","name":"routine: t","id":"j%s"}]' "$cnt" ;;
  stop) echo "stop $2" >>"$FAKE/log" ;;
  rm) echo "rm $2" >>"$FAKE/log" ;;
esac
EOS
mkdir -p "$T/bin"; printf '#!/bin/bash\nshift; exec "$@"\n' >"$T/bin/timeout"   # the laptop has no timeout; the 90 s cap is not under test
chmod +x "$T/claude" "$T/bin/timeout"; export PATH="$T/bin:$PATH"
run() { # run <STUCK_FIRST> <REFUSE_AT>: prints the exit code; log in $FAKE/log
  mkdir -p "$FAKE/cfg"; export FAKE
  ( set +e; claude="$T/claude"; label="routine: t"; name=t; task=x; profile=p; no_self_wakeups=a; why=""; need=""
    export CLAUDE_CONFIG_DIR="$FAKE/cfg" STUCK_FIRST=$1 REFUSE_AT=$2 STUCK_WAIT=2 STUCK_POLL=1
    label_of() { echo "$1"; }; trap 'echo "$why" >"$FAKE/why"' EXIT; . "$T/block.sh"; start_job >/dev/null 2>&1 ); echo $?
}
n=0
t() { n=$((n+1)); FAKE="$T/f$n"; rc=$(run "$@"); }
t 0 0; [ "$rc" = 0 ] && [ "$(grep -c '^start' "$FAKE/log")" = 1 ] && ! grep -q '^stop' "$FAKE/log" && ok "healthy job: started once, nothing stopped" || bad "healthy job rc=$rc"
t 1 0; [ "$rc" = 0 ] && [ "$(grep -c '^start' "$FAKE/log")" = 2 ] && grep -q '^stop j1' "$FAKE/log" && grep -q '^rm j1' "$FAKE/log" && ok "stuck then ok: stopped, removed, started once more, exit 0" || bad "stuck-then-ok rc=$rc: $(tr '\n' ' ' <"$FAKE/log")"
t 2 0; [ "$rc" = 1 ] && [ "$(grep -c '^start' "$FAKE/log")" = 2 ] && grep -q '^stop j2' "$FAKE/log" && grep -q 'startup dialog' "$FAKE/why" && ok "stuck twice: exit 1 with a reason for the Telegram message" || bad "stuck twice rc=$rc: $(tr '\n' ' ' <"$FAKE/log")"
t 0 1; [ "$rc" = 1 ] && [ "$(grep -c '^start' "$FAKE/log")" = 1 ] && ok "refused start: exit 1, no retry" || bad "refused rc=$rc"
t 1 2; [ "$rc" = 1 ] && grep -q 'refused' "$FAKE/why" && ok "second start refused: exit 1" || bad "second refused rc=$rc"
[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
